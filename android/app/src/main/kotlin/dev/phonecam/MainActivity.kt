package dev.phonecam

import android.Manifest
import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.IBinder
import android.view.SurfaceHolder
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import dev.phonecam.ui.AspectSurfaceView

/**
 * Landscape control screen: Start/Stop the service, show IP:port and pairing code, camera preview
 * (attached to the service while this Activity is visible), and a "Dim screen" black overlay.
 *
 * Orientation is sensorLandscape: both landscape directions. Turning between them neither restarts
 * this Activity (configChanges) nor touches the stream, which the service owns. The preview needs no
 * change either: the box keeps its landscape aspect, and the camera tags its preview buffers with
 * NATIVE_WINDOW_TRANSFORM_INVERSE_DISPLAY, so SurfaceFlinger keeps the SurfaceView picture upright
 * whichever way the display is turned. How the phone is held reaches the PC in STATUS `rotation`.
 */
class MainActivity : Activity(), SurfaceHolder.Callback {
    private lateinit var preview: AspectSurfaceView
    private lateinit var previewHint: TextView
    private lateinit var address: TextView
    private lateinit var codeView: TextView
    private lateinit var status: TextView
    private lateinit var dimOverlay: View
    private lateinit var toggle: Button
    private var toggleBg = R.drawable.bg_toggle_start   // as set by the Epoch.Button.Toggle style
    private val main = Handler(Looper.getMainLooper())
    private var pending = Pending.None
    private val pendingTimeout = Runnable {   // e.g. a start that failed before the service came up
        pending = Pending.None
        render()
    }

    private var service: StreamService? = null
    private var bound = false
    private var surfaceReady = false
    private var surfaceW = 0
    private var surfaceH = 0
    private var attached = false

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            val s = (binder as StreamService.LocalBinder).service
            service = s
            s.onStateChanged = { onServiceState() }
            onServiceState()
        }

        override fun onServiceDisconnected(name: ComponentName) {
            service = null
            attached = false
            render()
        }

        override fun onBindingDied(name: ComponentName) {
            // Service was stopped: this binding is dead; bind again to see the next start.
            unbind()
            bind()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        preview = findViewById(R.id.preview)
        previewHint = findViewById(R.id.previewHint)
        address = findViewById(R.id.address)
        codeView = findViewById(R.id.code)
        status = findViewById(R.id.status)
        dimOverlay = findViewById(R.id.dimOverlay)
        preview.holder.addCallback(this)

        toggle = findViewById(R.id.toggle)
        toggle.setOnClickListener { onToggle() }
        findViewById<Button>(R.id.dim).setOnClickListener { setDimmed(true) }
        dimOverlay.setOnClickListener { setDimmed(false) }

        codeView.text = pairingCode(this)
        requestMissingPermissions()
    }

    override fun onStart() {
        super.onStart()
        bind()
        render()
    }

    override fun onDestroy() {
        main.removeCallbacks(pendingTimeout)
        super.onDestroy()
    }

    override fun onStop() {
        detach()
        unbind()
        super.onStop()
    }

    private fun bind() {
        // Flags 0: observe the service without creating it or keeping it alive.
        bound = bindService(Intent(this, StreamService::class.java), connection, 0)
    }

    private fun unbind() {
        service?.onStateChanged = null
        service = null
        attached = false
        if (bound) unbindService(connection)
        bound = false
    }

    /** The service's existence is the truth, not the last tap; [pending] only covers the gap. */
    private fun onToggle() {
        if (pending != Pending.None) return
        if (service != null) {
            setPending(Pending.Stopping)
            detach()
            stopService(Intent(this, StreamService::class.java))
        } else if (startStreamingService()) {
            setPending(Pending.Starting)
        }
    }

    private fun setPending(p: Pending) {
        pending = p
        main.removeCallbacks(pendingTimeout)
        if (p != Pending.None) main.postDelayed(pendingTimeout, PENDING_MS)
        render()
    }

    private fun startStreamingService(): Boolean {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            Toast.makeText(this, "Camera permission is required", Toast.LENGTH_SHORT).show()
            requestMissingPermissions()
            return false
        }
        return try {
            startForegroundService(Intent(this, StreamService::class.java))
            true
        } catch (e: Exception) {
            Toast.makeText(this, "Could not start: ${e.message}", Toast.LENGTH_SHORT).show()
            false
        }
    }

    private fun requestMissingPermissions() {
        val wanted = buildList {
            add(Manifest.permission.CAMERA)
            add(Manifest.permission.RECORD_AUDIO)
            if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
        }.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (wanted.isNotEmpty()) requestPermissions(wanted.toTypedArray(), 1)
    }

    private fun onServiceState() {
        val s = service ?: return
        s.previewSize?.let {
            preview.setAspect(it.width, it.height)
            if (surfaceW != it.width || surfaceH != it.height) preview.holder.setFixedSize(it.width, it.height)
        }
        maybeAttach()
        render()
    }

    private fun maybeAttach() {
        val s = service ?: return
        val size = s.previewSize ?: return
        if (attached || !surfaceReady || surfaceW != size.width || surfaceH != size.height) return
        s.attachPreview(preview.holder.surface)
        attached = true
    }

    private fun detach() {
        if (attached) service?.detachPreview()
        attached = false
    }

    private fun render() {
        val s = service
        address.text = if (s == null) "Not running" else "${s.ip ?: "No Wi-Fi"}:${StreamService.PORT}"
        status.text = s?.statusLine() ?: "Press Start to stream"
        codeView.text = s?.code ?: pairingCode(this)   // the service rotates it after many wrong codes
        previewHint.visibility = if (s == null) View.VISIBLE else View.GONE
        // Stopped: hide the SurfaceView so it does not keep showing the camera's last frame. Hiding
        // destroys its surface (surfaceDestroyed detaches); showing it again recreates it and re-attaches.
        val previewVis = if (s == null) View.INVISIBLE else View.VISIBLE
        if (preview.visibility != previewVis) preview.visibility = previewVis

        val settled = settle(pending, running = s != null)
        if (settled != pending) {
            pending = settled
            main.removeCallbacks(pendingTimeout)
        }
        val ui = toggleUi(running = s != null, pending = pending)
        toggle.text = ui.label
        val bg = if (ui.look == ToggleLook.Start) R.drawable.bg_toggle_start else R.drawable.bg_toggle_stop
        if (bg != toggleBg) {
            toggle.setBackgroundResource(bg)
            toggleBg = bg
        }
        toggle.isEnabled = ui.enabled
    }

    private companion object {
        const val PENDING_MS = 4000L
    }

    private fun setDimmed(dim: Boolean) {
        dimOverlay.visibility = if (dim) View.VISIBLE else View.GONE
        window.attributes = window.attributes.apply {
            screenBrightness = if (dim) 0.01f else WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        }
        if (dim) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    // ---- SurfaceHolder.Callback ----

    override fun surfaceCreated(holder: SurfaceHolder) = Unit

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        if (attached && (width != surfaceW || height != surfaceH)) detach()
        surfaceReady = true
        surfaceW = width
        surfaceH = height
        maybeAttach()
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        detach()   // blocks until the camera no longer draws into this surface
        surfaceReady = false
        surfaceW = 0
        surfaceH = 0
    }
}
