package dev.phonecam

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.content.res.ColorStateList
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.os.IBinder
import android.view.SurfaceHolder
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.SeekBar
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import java.text.DateFormat
import java.util.Date
import dev.phonecam.net.PairedPcs
import dev.phonecam.net.PrefsPcStorage
import dev.phonecam.net.UsbCableWatcher
import dev.phonecam.net.openTetherSettings
import dev.phonecam.ui.AspectSurfaceView
import dev.phonecam.ui.CornerBracketsDrawable
import dev.phonecam.ui.DotGridDrawable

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
    private lateinit var previewHint: View
    private lateinit var previewSignal: TextView
    private lateinit var previewPath: TextView
    private lateinit var previewCover: View
    private lateinit var address: TextView
    private lateinit var tether: Button
    private lateinit var codeView: TextView
    private lateinit var codeRow: View
    private lateinit var pair: Button
    private lateinit var allowOld: Switch
    private var openingPair = false   // PairActivity needs the camera: do not attach the preview again before onStop
    private val stateHook: () -> Unit = { onServiceState() }
    private lateinit var status: TextView
    private lateinit var dimOverlay: View
    private lateinit var toggle: Button
    private lateinit var sendCamera: Switch
    private lateinit var sendMic: Switch
    private lateinit var usageView: TextView
    private lateinit var focusAuto: Switch
    private lateinit var focusSlider: SeekBar
    private lateinit var focusValue: TextView
    private lateinit var focusHint: TextView
    private var focusDragging = false
    private var focusRendering = false   // setting the widgets from the service: not a user change
    private var focusPending: Float? = null   // the latest slider value not sent yet
    private var focusQueued = false
    private val usageTick = object : Runnable {   // the running time, once a second while visible
        override fun run() {
            renderUsage()
            main.postDelayed(this, 1000)
        }
    }
    private var sending = Sending()
    private var toggleBg = R.drawable.bg_toggle_start   // as set by the Epoch.Button.Toggle style
    private val main = Handler(Looper.getMainLooper())
    private var pending = Pending.None
    private val pendingTimeout = Runnable {   // e.g. a start that failed before the service came up
        pending = Pending.None
        render()
    }

    private val usbCable by lazy { UsbCableWatcher(this) { render() } }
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
            s.onStateChanged = stateHook
            onServiceState()
        }

        override fun onServiceDisconnected(name: ComponentName) {
            service = null
            attached = false
            render()
            renderFocus(null)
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
        previewSignal = findViewById(R.id.previewSignal)
        previewPath = findViewById(R.id.previewPath)
        paintBackdrop()
        previewCover = findViewById(R.id.previewCover)
        address = findViewById(R.id.address)
        tether = findViewById(R.id.tether)
        tether.setOnClickListener {
            if (!openTetherSettings(this))
                Toast.makeText(this, "Open Settings and search for USB tethering", Toast.LENGTH_LONG).show()
        }
        codeView = findViewById(R.id.code)
        codeRow = findViewById(R.id.codeRow)
        pair = findViewById(R.id.pair)
        pair.setOnClickListener {
            openingPair = true
            detach()   // returns when the camera is free for the scanner
            startActivity(Intent(this, PairActivity::class.java))
        }
        findViewById<Button>(R.id.pairedPcs).setOnClickListener { showPairedPcs() }
        allowOld = findViewById(R.id.allowOld)
        allowOld.isChecked = loadAllowOld(this)
        allowOld.setOnCheckedChangeListener { _, on ->
            saveAllowOld(this, on)
            service?.setAllowOld(on)
            render()
        }
        status = findViewById(R.id.status)
        dimOverlay = findViewById(R.id.dimOverlay)
        preview.holder.addCallback(this)

        toggle = findViewById(R.id.toggle)
        toggle.setOnClickListener { onToggle() }
        findViewById<Button>(R.id.dim).setOnClickListener { setDimmed(true) }
        dimOverlay.setOnClickListener { setDimmed(false) }

        sendCamera = findViewById(R.id.sendCamera)
        sendMic = findViewById(R.id.sendMic)
        sending = loadSending(this)
        renderSending()
        sendCamera.setOnCheckedChangeListener { _, on -> onSending(sending.with(video = on)) }
        sendMic.setOnCheckedChangeListener { _, on ->
            if (on && !hasMicPermission()) askForMic() else onSending(sending.with(audio = on))
        }

        usageView = findViewById(R.id.usage)
        setupFocus()
        findViewById<Button>(R.id.usageHistory).setOnClickListener { showUsageHistory() }

        codeView.text = pairingCode(this)
        requestMissingPermissions()

        findViewById<Button>(R.id.updateDownload).setOnClickListener { onUpdateNow() }
        findViewById<Button>(R.id.updateNotes).setOnClickListener { showUpdateNotes() }
        findViewById<Button>(R.id.updateSkip).setOnClickListener {
            update?.let { UpdateCheck.skip(this, it.version) }
            showUpdate(null)
        }
        UpdateCheck.check(this, appVersion()) { showUpdate(it) }
    }

    // -- update card (UpdateCheck.kt) -------------------------------------------------------------

    private var update: Release? = null

    private fun appVersion(): String = try {
        @Suppress("DEPRECATION")
        packageManager.getPackageInfo(packageName, 0).versionName ?: "0"
    } catch (e: PackageManager.NameNotFoundException) {
        "0"
    }

    /** The card for a release newer than this build and not skipped; hidden otherwise. */
    private fun showUpdate(release: Release?) {
        if (isFinishing || isDestroyed) return
        val local = appVersion()
        val show = release != null && UpdateCheck.isNewer(release.version, local) &&
            release.version != UpdateCheck.skipped(this)
        update = if (show) release else null
        findViewById<View>(R.id.updateCard).visibility = if (show) View.VISIBLE else View.GONE
        if (show) findViewById<TextView>(R.id.updateText).text =
            "Pixe11 ${release!!.version} is out. You have $local. Update now downloads and installs it; " +
            "your pairing code and settings stay."
    }

    // -- one-click update (ApkInstaller.kt) -------------------------------------------------------

    private val updateCancel = java.util.concurrent.atomic.AtomicBoolean(false)
    private var updating = false

    private fun setUpdating(text: String?) {
        updating = text != null
        findViewById<Button>(R.id.updateDownload).text = if (updating) "Cancel" else "Update now"
        findViewById<Button>(R.id.updateSkip).isEnabled = !updating
        if (text != null) findViewById<TextView>(R.id.updateText).text = text
        else showUpdate(update)
    }

    private fun onUpdateNow() {
        val r = update ?: return
        if (updating) {
            updateCancel.set(true)
            return
        }
        if (!ApkInstaller.canInstall(this)) {
            AlertDialog.Builder(this)
                .setTitle("Allow Pixe11 to install its update")
                .setMessage("Android asks once: turn on \"Allow from this source\" for Pixe11, come back, " +
                    "and tap Update now again.")
                .setPositiveButton("Open settings") { _, _ ->
                    try {
                        startActivity(Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            Uri.parse("package:$packageName")))
                    } catch (e: Exception) {
                        openUrl(r.apkUrl)
                    }
                }
                .setNegativeButton("Download instead") { _, _ -> openUrl(r.apkUrl) }
                .show()
            return
        }
        if (service != null) {
            AlertDialog.Builder(this)
                .setTitle("Update Pixe11 ${r.version}?")
                .setMessage("Installing ends the stream to the PC. Start it again after the update.")
                .setPositiveButton("Update") { _, _ -> startUpdate(r) }
                .setNegativeButton("Not now", null)
                .show()
        } else startUpdate(r)
    }

    private fun startUpdate(r: Release) {
        updateCancel.set(false)
        setUpdating("Downloading…")
        val main = android.os.Handler(mainLooper)
        Thread({
            val error = try {
                val apk = ApkInstaller.download(this, r, updateCancel) { done, total ->
                    val text = if (total > 0) "Downloading ${100 * done / total}%…" else "Downloading ${done / 1_000_000} MB…"
                    main.post { if (updating) findViewById<TextView>(R.id.updateText).text = text }
                }
                ApkInstaller.check(this, apk)?.let { "Not installed: $it." } ?: run {
                    ApkInstaller.install(this, apk)
                    null
                }
            } catch (e: Exception) {
                if (updateCancel.get()) "" else "Couldn't update: ${e.message ?: e.javaClass.simpleName}."
            }
            main.post {
                if (isFinishing || isDestroyed) return@post
                setUpdating(null)
                if (!error.isNullOrEmpty()) Toast.makeText(this, error, Toast.LENGTH_LONG).show()
            }
        }, "pixe11-apk").start()
    }

    private fun showUpdateNotes() {
        val r = update ?: return
        AlertDialog.Builder(this)
            .setTitle("What's new in ${r.version}")
            .setMessage(UpdateCheck.plainNotes(r.notes).ifEmpty { "No notes. See the release page." })
            .setPositiveButton("Update now") { _, _ -> onUpdateNow() }
            .setNeutralButton("Release page") { _, _ -> openUrl(r.pageUrl) }
            .setNegativeButton("Close", null)
            .show()
    }

    private fun openUrl(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (e: android.content.ActivityNotFoundException) {
            Toast.makeText(this, "No browser to open $url", Toast.LENGTH_LONG).show()
        }
    }

    override fun onStart() {
        super.onStart()
        openingPair = false
        bind()
        usbCable.start()
        render()
        main.post(usageTick)
    }

    override fun onDestroy() {
        main.removeCallbacks(pendingTimeout)
        super.onDestroy()
    }

    override fun onStop() {
        main.removeCallbacks(usageTick)
        usbCable.stop()
        detach()
        unbind()
        super.onStop()
    }

    private fun bind() {
        // Flags 0: observe the service without creating it or keeping it alive.
        bound = bindService(Intent(this, StreamService::class.java), connection, 0)
    }

    private fun unbind() {
        service?.let { if (it.onStateChanged === stateHook) it.onStateChanged = null }   // PairActivity may have its own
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
            add(Manifest.permission.CAMERA)   // the mic is asked for when it is switched on (askForMic)
            if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
        }.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (wanted.isNotEmpty()) requestPermissions(wanted.toTypedArray(), 1)
    }

    private fun onServiceState() {
        val s = service ?: return
        if (s.micTurnedOnByPc) {   // the PC switched the mic on (stored by the service)
            s.micTurnedOnByPc = false
            sending = sending.with(audio = true)
            renderSending()
        }
        if (s.micRequested) {
            s.micRequested = false
            askForMic()
        }
        renderFocus(s)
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
        if (attached || openingPair || !surfaceReady || surfaceW != size.width || surfaceH != size.height) return
        s.attachPreview(preview.holder.surface)
        attached = true
    }

    private fun detach() {
        if (attached) service?.detachPreview()
        attached = false
    }

    /** Card 02: persisted at once, applied live by a running service. */
    private fun onSending(next: Sending) {
        if (next != sending) {
            sending = next
            saveSending(this, next)
            service?.setSending(next)
        }
        renderSending()
        render()
    }

    /** The last switch still on is disabled, so both can never be off. */
    private fun renderSending() {
        if (sendCamera.isChecked != sending.video) sendCamera.isChecked = sending.video
        if (sendMic.isChecked != sending.audio) sendMic.isChecked = sending.audio
        sendCamera.isEnabled = sending.audio
        sendMic.isEnabled = sending.video
    }

    private fun render() {
        val s = service
        address.text = if (s == null) "Not running" else s.address ?: "No Wi-Fi · USB cable only"
        tether.visibility = if (usbCable.offer) View.VISIBLE else View.GONE
        status.text = s?.statusLine() ?: "Press Start to stream"
        codeRow.visibility = if (allowOld.isChecked) View.VISIBLE else View.GONE
        pair.isEnabled = s != null
        pair.alpha = if (s != null) 1f else 0.5f
        codeView.text = s?.code ?: pairingCode(this)   // the service rotates it after many wrong codes
        status.compoundDrawableTintList = ColorStateList.valueOf(getColor(when (
            statusTone(running = s != null, pcConnected = s?.pcConnected == true, error = s?.hasError == true)) {
            StatusTone.Idle -> R.color.px_text_3
            StatusTone.Waiting -> R.color.px_warning
            StatusTone.Live -> R.color.px_accent_hover
            StatusTone.Error -> R.color.px_danger
        }))
        val cameraOff = s != null && !sending.video
        previewSignal.text = if (s == null) "[ Press Start ]" else "[ Camera off ]"
        previewPath.text = if (s == null) "camera ··· wi-fi ··· pixe11 pc" else "sending the mic only"
        previewHint.visibility = if (s != null && !cameraOff) View.GONE else View.VISIBLE
        // Camera off: the preview surface stays attached (covered), so switching the camera back on opens
        // one camera session for encoder + preview. Re-adding the preview right after the encoder starts
        // makes a second session that the Qualcomm encoder does not survive (seen on the S25 Ultra).
        previewCover.visibility = if (cameraOff) View.VISIBLE else View.GONE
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
            toggle.setTextColor(getColor(if (ui.look == ToggleLook.Start) R.color.px_on_accent else R.color.px_on_danger))
            toggleBg = bg
        }
        toggle.isEnabled = ui.enabled
        toggle.alpha = if (ui.enabled) 1f else 0.5f
    }

    /** Card 02: "Camera + mic 12:34" while the PC gets them, else "Not in use". */
    private fun renderUsage() {
        val u = service?.usage
        usageView.text = if (u != null && u.running) {
            val what = if (u.camera && u.mic) "Camera + mic" else if (u.camera) "Camera" else "Mic"
            "$what ${formatDuration(u.elapsedMs())}"
        } else "Not in use"
    }

    /** The PCs that may connect; a tap asks whether to remove one, which also ends its stream. */
    private fun showPairedPcs() {
        // Stopped: read the stored list; there is no server that could have another one in use.
        val pcs = service?.pairedPcs ?: PairedPcs(PrefsPcStorage(prefs(this)), StreamService::log)
        val list = pcs.list().sortedByDescending { it.lastUsed }
        val fmt = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT)
        AlertDialog.Builder(this)
            .setTitle(if (list.isEmpty()) "Paired PCs: none yet" else "Paired PCs (tap one to remove it)")
            .setItems(list.map { "${it.name}\nLast used ${fmt.format(Date(it.lastUsed))}" }.toTypedArray()) { _, i ->
                AlertDialog.Builder(this)
                    .setTitle("Remove ${list[i].name}?")
                    .setMessage("It can no longer connect until you pair it again.")
                    .setPositiveButton("Remove") { _, _ ->
                        if (!pcs.remove(list[i].id))
                            Toast.makeText(this, "The phone could not save this. Try again.", Toast.LENGTH_LONG).show()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
            .setPositiveButton("Close", null)
            .show()
    }

    /** The last 100 sessions, newest first; Clear empties the log. */
    private fun showUsageHistory() {
        val history = service?.usage?.history ?: loadUsage(this).toMutableList()
        val fmt = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT)
        val lines = history.map { "${fmt.format(Date(it.startMs))}  ·  ${it.kind}  ·  ${formatDuration(it.durationMs)}" }
        AlertDialog.Builder(this)
            .setTitle(if (lines.isEmpty()) "Usage history: nothing yet" else "Usage history (last ${lines.size})")
            .setItems(lines.toTypedArray(), null)
            .setPositiveButton("Close", null)
            .setNeutralButton("Clear") { _, _ ->
                history.clear()
                saveUsage(this, emptyList())
            }
            .show()
    }

    /** Card 03: Autofocus, or a distance on the slider; sent at most ~15 times a second while dragging. */
    private fun setupFocus() {
        focusAuto = findViewById(R.id.focusAuto)
        focusSlider = findViewById(R.id.focusSlider)
        focusValue = findViewById(R.id.focusValue)
        focusHint = findViewById(R.id.focusHint)
        focusSlider.max = FOCUS_STEPS
        focusAuto.setOnCheckedChangeListener { _, auto ->
            if (focusRendering) return@setOnCheckedChangeListener
            val max = service?.focusMax ?: return@setOnCheckedChangeListener
            val d = if (auto) null else sliderToDiopters(focusSlider.progress, max)
            focusValue.text = focusLabel(d?.toDouble())
            service?.setFocus(d)
        }
        focusSlider.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(bar: SeekBar, pos: Int, fromUser: Boolean) {
                if (!fromUser || focusRendering) return
                val max = service?.focusMax ?: return
                val d = sliderToDiopters(pos, max)
                focusRendering = true
                focusAuto.isChecked = false   // moving the slider means manual focus
                focusRendering = false
                focusValue.text = focusLabel(d.toDouble())
                focusPending = d
                if (!focusQueued) {
                    focusQueued = true
                    main.postDelayed(::flushFocus, FOCUS_SEND_MS)
                }
            }

            override fun onStartTrackingTouch(bar: SeekBar) { focusDragging = true }

            override fun onStopTrackingTouch(bar: SeekBar) { focusDragging = false }
        })
        renderFocus(null)
    }

    private fun flushFocus() {
        focusQueued = false
        focusPending?.let { service?.setFocus(it) }
        focusPending = null
    }

    /** The service's focus on card 03, unless the user is moving the slider. */
    private fun renderFocus(s: StreamService?) {
        val max = s?.focusMax
        focusAuto.isEnabled = max != null
        focusSlider.isEnabled = max != null
        focusHint.text = when {
            s == null -> "Press Start to choose the focus."
            max == null -> "This lens has a fixed focus."
            else -> "Left: far away. Right: as close as this lens focuses. The PC shows the same."
        }
        if (max == null || focusDragging || focusQueued) return
        val d = s.focusDiopters
        focusRendering = true
        focusAuto.isChecked = d == null
        if (d != null) focusSlider.progress = dioptersToSlider(d.toDouble(), max)
        focusValue.text = focusLabel(d?.toDouble())
        focusRendering = false
    }

    private fun hasMicPermission() =
        checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    /**
     * The Microphone switch was turned on without the permission: it stays off while a short sheet says what
     * the PC needs (VB-CABLE), then Android asks. Granted turns it on (onRequestPermissionsResult).
     */
    private fun askForMic() {
        renderSending()   // back to off until the permission is there
        AlertDialog.Builder(this)
            .setTitle("Use this phone as a PC microphone")
            .setMessage(
                "Pixe11 sends the phone's microphone to the PC. To use it in Zoom, Teams or Discord, install " +
                    "VB-CABLE on the PC (vb-audio.com/Cable), then pick \"Pixe11 Microphone\" there.\n\n" +
                    "Next, Android asks to let Pixe11 record audio."
            )
            .setPositiveButton("Continue") { _, _ ->
                requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQUEST_MIC)
            }
            .setNegativeButton("Not now", null)
            .show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, results)
        if (requestCode != REQUEST_MIC) return
        when {
            hasMicPermission() -> onSending(sending.with(audio = true))
            // denied for good ("Don't ask again", or a second No): only the app's settings page can allow it
            !shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO) ->
                AlertDialog.Builder(this)
                    .setTitle("Microphone is blocked")
                    .setMessage("Android won't ask again. To send the mic, allow Microphone for Pixe11 in its settings.")
                    .setPositiveButton("Open settings") { _, _ ->
                        startActivity(
                            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
                        )
                    }
                    .setNegativeButton("Close", null)
                    .show()
            else -> Toast.makeText(this, "Microphone stays off: no permission to record audio", Toast.LENGTH_LONG).show()
        }
    }

    private companion object {
        const val PENDING_MS = 4000L
        const val REQUEST_MIC = 2
        const val FOCUS_SEND_MS = 66L
    }

    /** The dot grid behind everything and the viewfinder brackets over the preview well (as on the PC). */
    private fun paintBackdrop() {
        val dp = resources.displayMetrics.density
        findViewById<View>(R.id.root).background = DotGridDrawable(
            getColor(R.color.px_bg), getColor(R.color.px_grid), resources.getDimension(R.dimen.grid_step), 1f * dp)
        findViewById<View>(R.id.previewWell).foreground =
            CornerBracketsDrawable(getColor(R.color.px_border_strong), 1.5f * dp, arm = 14 * dp, inset = 14 * dp)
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
