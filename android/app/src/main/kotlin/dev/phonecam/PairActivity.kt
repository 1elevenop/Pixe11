package dev.phonecam

import android.Manifest
import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.view.SurfaceHolder
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.TextView
import dev.phonecam.net.PairingProof
import dev.phonecam.net.PairingSession
import dev.phonecam.net.PairingSession.State
import dev.phonecam.ui.AspectSurfaceView
import dev.phonecam.ui.CornerBracketsDrawable
import dev.phonecam.ui.DotGridDrawable

/**
 * "Pair a PC": while this screen is visible, one new PC may pair. Leaving it, or locking the phone, closes the
 * pairing. The scanner closes its camera before the pairing goes on, because a paired PC starts the stream's camera.
 */
class PairActivity : Activity(), SurfaceHolder.Callback {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var preview: AspectSurfaceView
    private lateinit var title: TextView
    private lateinit var text: TextView
    private lateinit var digits: TextView
    private lateinit var match: Button
    private lateinit var again: Button
    private lateinit var allowCamera: Button
    private lateinit var cancel: Button

    private var service: StreamService? = null
    private var bound = false
    private var surfaceReady = false
    private var scanner: QrScanner? = null
    private var scannerFailed = false
    private var scannedPc: String? = null
    private var confirmed: String? = null   // the digits the user said yes to
    private var asked = false
    private var leaving = false   // "Paired" is shown; it closes by itself
    private val leave = Runnable { finish() }
    private val stateHook: () -> Unit = { render() }

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            val s = (binder as StreamService.LocalBinder).service
            service = s
            s.onStateChanged = stateHook
            s.pairing.onState = { main.post { onPairing() } }
            s.pairing.open()
            render()
        }
        override fun onServiceDisconnected(name: ComponentName) = finish()
        override fun onBindingDied(name: ComponentName) = finish()   // the stream was stopped
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_pair)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        preview = findViewById(R.id.scan)
        title = findViewById(R.id.pairTitle)
        text = findViewById(R.id.pairText)
        digits = findViewById(R.id.pairDigits)
        match = findViewById(R.id.pairMatch)
        again = findViewById(R.id.pairAgain)
        allowCamera = findViewById(R.id.pairAllowCamera)
        cancel = findViewById(R.id.pairCancel)
        val dp = resources.displayMetrics.density
        findViewById<View>(R.id.pairRoot).background = DotGridDrawable(
            getColor(R.color.px_bg), getColor(R.color.px_grid), resources.getDimension(R.dimen.grid_step), 1f * dp)
        findViewById<View>(R.id.scanWell).foreground =
            CornerBracketsDrawable(getColor(R.color.px_border_strong), 1.5f * dp, arm = 14 * dp, inset = 14 * dp)
        preview.setAspect(QrScanner.WIDTH, QrScanner.HEIGHT)
        preview.holder.setFixedSize(QrScanner.WIDTH, QrScanner.HEIGHT)
        preview.holder.addCallback(this)
        match.setOnClickListener {
            val shown = (service?.pairing?.state as? State.Digits)?.text
            // Only for the number on the screen: another PC's could have replaced it at this moment.
            if (shown != null && spaced(shown) == digits.text.toString()) {
                confirmed = shown
                render()
                service?.pairing?.confirmDigits(shown)
            }
        }
        again.setOnClickListener {
            scannedPc = null
            confirmed = null
            scannerFailed = false
            service?.pairing?.open()
            render()
        }
        allowCamera.setOnClickListener {
            if (shouldShowRequestPermissionRationale(Manifest.permission.CAMERA)) askForCamera()
            else startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))
        }
        cancel.setOnClickListener { finish() }
    }

    override fun onStart() {
        super.onStart()
        scannedPc = null
        confirmed = null
        scannerFailed = false
        bound = bindService(Intent(this, StreamService::class.java), connection, 0)
        if (!bound) return finish()
        if (!mayScan() && !asked) {
            asked = true
            askForCamera()
        }
        render()
    }

    /** Every way out frees the camera first: MainActivity opens it again before this screen's onStop. */
    override fun finish() {
        stopScanner()
        super.finish()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (!leaving) super.onBackPressed()   // "Paired": see DONE_MS
    }

    override fun onStop() {
        main.removeCallbacks(leave)
        stopScanner()
        service?.let {
            it.pairing.onState = {}
            it.pairing.close()
            if (it.onStateChanged === stateHook) it.onStateChanged = null   // MainActivity may have set its own already
        }
        service = null
        if (bound) unbindService(connection)
        bound = false
        super.onStop()
    }

    private fun mayScan() = checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun askForCamera() = requestPermissions(arrayOf(Manifest.permission.CAMERA), 1)

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) = render()

    private fun onPairing() {
        val state = service?.pairing?.state ?: return
        if (state is State.Failed || state is State.Closed) scannedPc = null
        if (state !is State.Digits || state.text != confirmed) confirmed = null
        render()
    }

    private fun render() {
        val s = service
        val state = s?.pairing?.state ?: State.Waiting
        val noScan = when {
            !mayScan() -> NoScan.Permission
            s?.pcConnected == true -> NoScan.Busy
            scannerFailed -> NoScan.Failed
            else -> null
        }
        val ui = if (s?.noTls == true) PairScreen("Not possible", "This phone could not make its key, so it cannot pair. Restart the phone and try again.")
                 else pairScreen(state, scannedPc, confirmed != null, noScan)
        title.text = ui.title
        text.text = ui.text
        digits.text = ui.digits?.let(::spaced)
        digits.contentDescription = ui.digits?.toList()?.joinToString(" ")
        digits.visibility = visible(ui.digits != null)
        match.visibility = visible(ui.match)
        again.visibility = visible(ui.again)
        allowCamera.visibility = visible(ui.allowCamera)
        cancel.visibility = visible(!ui.done)
        cancel.text = if (ui.again) "Close" else "Cancel"
        if (ui.scan && s != null) startScanner() else stopScanner()
        preview.visibility = if (ui.scan) View.VISIBLE else View.INVISIBLE
        if (ui.done && !leaving) main.postDelayed(leave, DONE_MS)
        leaving = ui.done
    }

    private fun visible(on: Boolean) = if (on) View.VISIBLE else View.GONE

    private fun spaced(digits: String) = digits.take(3) + " " + digits.drop(3)

    private fun startScanner() {
        if (scanner != null || !surfaceReady) return
        scanner = QrScanner(this, preview.holder.surface,
            onText = { read -> PairingProof.parseQr(read)?.let { (secret, pc) -> main.post { onCode(secret, pc) } } },
            onFailed = { why ->
                StreamService.log("scanner: $why")
                main.post {
                    if (scanner != null) {
                        scannerFailed = true
                        render()
                    }
                }
            })
    }

    private fun stopScanner() {
        scanner?.close()
        scanner = null
    }

    private fun onCode(secret: ByteArray, pc: String) {
        val pairing = service?.pairing ?: return
        if (scanner == null || scannedPc != null) return   // read twice before the scanner stopped
        stopScanner()   // first: a paired PC opens the camera
        // Not taken: a code that already paired a PC, still on the screen for a moment. Look again.
        if (pairing.scanned(secret)) scannedPc = pc
        render()
    }

    // ---- SurfaceHolder.Callback ----

    override fun surfaceCreated(holder: SurfaceHolder) = Unit

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        surfaceReady = width == QrScanner.WIDTH && height == QrScanner.HEIGHT
        if (surfaceReady) render()
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        surfaceReady = false
        stopScanner()
    }

    private companion object {
        /**
         * How long "Paired" stays. MainActivity then shows the camera again, and must not add its preview while the
         * encoder is just starting: some Qualcomm encoders stop at that (see MainActivity.render).
         */
        const val DONE_MS = 4000L
    }
}
