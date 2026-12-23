package dev.phonecam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.Manifest
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.hardware.camera2.CameraManager
import android.os.Binder
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.net.wifi.WifiManager
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.view.OrientationEventListener
import android.view.Surface
import dev.phonecam.camera.CameraCaps
import dev.phonecam.camera.CameraController
import dev.phonecam.camera.CameraSettings
import dev.phonecam.camera.ControlHandler
import dev.phonecam.camera.Size2
import dev.phonecam.camera.SizeCap
import dev.phonecam.camera.availableCodecs
import dev.phonecam.camera.helloJson
import dev.phonecam.camera.previewSize
import dev.phonecam.camera.readCameraCaps
import dev.phonecam.camera.lensCharacteristics
import dev.phonecam.camera.withDefaultFirst
import dev.phonecam.camera.sizeCaps
import dev.phonecam.media.AudioCapture
import dev.phonecam.media.CodecConfigAccumulator
import dev.phonecam.media.MicState
import dev.phonecam.media.ConfigFallback
import dev.phonecam.media.StallWatch
import dev.phonecam.media.StatsMeter
import dev.phonecam.media.StreamConfig
import dev.phonecam.media.VideoEncoder
import dev.phonecam.net.Advertiser
import dev.phonecam.net.AuthGate
import dev.phonecam.net.MsgType
import dev.phonecam.net.PairedPcs
import dev.phonecam.net.PairingSession
import dev.phonecam.net.PhoneIdentity
import dev.phonecam.net.PrefsPcStorage
import dev.phonecam.net.ServerListener
import dev.phonecam.net.StreamServer
import dev.phonecam.net.TetherAddressWatcher
import dev.phonecam.net.WifiAddressWatcher
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Foreground service (type camera) owning the StreamServer, the camera and the encoder.
 *
 * Threading: all streaming state (config, encoder, preview surface, camera targets) is confined to the
 * "phonecam-control" HandlerThread. Server callbacks (reader/writer/encoder threads) and the Activity
 * (main thread) only post to it — the Activity's preview attach/detach waits for completion so the
 * SurfaceView's surface is never used after surfaceDestroyed returns. [encoder] is also read
 * (volatile) from server threads for keyframe requests.
 *
 * CONTROL: camera commands run through [ControlHandler] on the control thread; settings go to the
 * camera without touching the encoder, `stream` / `switch_camera` restart through [restartStream].
 *
 * Battery: the encoder runs only while a client is authed; the camera runs while there is an encoder
 * or an attached preview.
 *
 * Orientation: while a client is authed an [OrientationEventListener] (here, not in the Activity, so
 * it keeps working with the screen dimmed or off) tracks how the phone is held. STATUS carries the
 * resulting `rotation` the PC applies ([streamRotation]); a change is sent at once.
 */
class StreamService : Service() {
    inner class LocalBinder : Binder() {
        val service: StreamService get() = this@StreamService
    }

    private val binder = LocalBinder()
    private val main = Handler(Looper.getMainLooper())
    private val ctlThread = HandlerThread("phonecam-control").apply { start() }
    private val ctl = Handler(ctlThread.looper)

    /** The PCs that may connect, and the window in which a new one pairs. For the screen; set in onCreate. */
    lateinit var pairedPcs: PairedPcs
        private set
    lateinit var pairing: PairingSession
        private set
    /** "Allow old versions" as stored. Read by the server's threads. */
    @Volatile private var allowOld = false

    /** This phone has no key, so no PC can pair or connect encrypted. */
    @Volatile var noTls = false
        private set
    /** A PC with an old version was refused since the last connection. */
    @Volatile private var oldRefused = false
    private lateinit var server: StreamServer
    private lateinit var camera: CameraController
    private lateinit var wifi: WifiAddressWatcher
    private lateinit var tether: TetherAddressWatcher
    private lateinit var advertiser: Advertiser
    private lateinit var cameraManager: CameraManager
    private lateinit var orientationListener: OrientationEventListener
    private var foreground = false   // main thread

    /** Pairing code in force (rotated after too many wrong codes). Read on main. */
    @Volatile lateinit var code: String
        private set

    /** Wrong pairing codes since the last successful pairing, shown in the UI and notification. */
    @Volatile var failedPairings = 0
        private set

    // Control-thread confined.
    @Volatile private var cfg = StreamConfig()   // immutable; read by statusLine() on main
    private var cameraId = "0"
    private var codecs = listOf("h264")
    private var preview: Surface? = null
    private val fallback = ConfigFallback { ConfigFallback.chainFor(h264Sizes(cameraId), codecs) }
    private var cameras = mapOf<String, CameraCaps>()
    private var controls: ControlHandler? = null   // null until the camera list is read
    private var defaultCameraId = "0"               // HELLO's first camera

    @Volatile private var encoder: VideoEncoder? = null
    private var encoderWatch: StallWatch? = null   // the running encoder's; control thread
    /** Card 02: what is sent. Written on the control thread (read by statusLine() on main). */
    @Volatile private var sending = Sending()
    /** The PC asked for the mic while card 02 had it off and there is no permission yet: the Activity asks. */
    @Volatile var micRequested = false
    /** The PC switched card 02's mic on: the Activity shows it once and clears this. */
    @Volatile var micTurnedOnByPc = false
    private val mic = MicState()   // survives until the capture exists; applied by startAudio
    @Volatile private var audio: AudioCapture? = null   // created/cleared on the control thread
    @Volatile private var hello = JSONObject()
    @Volatile private var serverError: String? = null

    // Control-thread confined (acquired/released only in the posted authed/gone/teardown blocks).
    private val meter = StatsMeter()   // fed from the encoder output thread; thread-safe itself
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLocks = emptyList<WifiManager.WifiLock>()
    private val held = HeldOrientation()   // kept across clients: the phone is still held the same way
    @Volatile private var firstReading = true
    private var statusRunning = false
    private var sentRotation: Int? = null
    private val statusTick = object : Runnable {
        override fun run() {
            try {
                checkEncoderStall()
            } catch (t: Throwable) {
                log("stall check failed: $t")
            }
            try {
                sendStatus()
            } catch (t: Throwable) {
                log("status tick failed: $t")
            }
            ctl.postDelayed(this, STATUS_MS)   // always rescheduled; gone/destroy remove it
        }
    }

    /** Preview SurfaceView buffer size (16:9, <= 1080p); null until the camera list is read. */
    @Volatile var previewSize: Size2? = null
        private set

    /** Usage timer (card 02): runs while the PC gets the camera and/or the mic. Main thread. */
    lateinit var usage: UsageLog
        private set

    /** Main-thread UI hook, invoked whenever anything shown by [statusLine] may have changed. */
    var onStateChanged: (() -> Unit)? = null

    /** What to type on the PC: the Wi-Fi address, else the USB tethering one, else null. Read on main. */
    val address: String? get() = wifi.address?.let { "$it:$PORT" } ?: tether.address?.let { "$it:$PORT (USB)" }
    val streaming: Boolean get() = encoder != null

    /** A PC has paired and is connected (the status dot turns cobalt). */
    val pcConnected: Boolean get() = ::server.isInitialized && server.clientConnected
    val hasError: Boolean get() = serverError != null

    fun statusLine(): String = serverError ?: (when {
        streaming -> "Streaming ${cfg.width}x${cfg.height} @ ${cfg.fps} fps" + (if (audio == null) "  ·  no mic" else "")
        server.clientConnected && audio != null -> "Streaming mic only"
        server.clientConnected -> "Connected, sending nothing"
        oldRefused -> "Update Pixe11 on the PC. This version is not encrypted."
        else -> "Waiting for PC"
    } + (if (server.clientConnected && server.currentPcId == null) "  ·  not encrypted" else "") + failedPairings.let { n -> if (n > 0) "  ·  $n failed pairing attempt${if (n == 1) "" else "s"}" else "" })

    private val listener = object : ServerListener {
        override fun onClientAuthed() {
            oldRefused = false
            // Synchronously, on the reader thread: ordered ahead of any mic command that follows.
            mic.newSession()
            post("authed") {
                fallback.newEpisode()   // a fresh client gets a fresh set of attempts
                acquireLocks()
                startStatusTicker()
                resetCameraForNewClient()
                if (sending.video) startStreaming()
                else server.setConfig(cfg.toJson(cameraId))   // the PC's stream widgets still get a CONFIG
                startAudio()
            }
        }
        override fun onOldRefused() {
            oldRefused = true
            main.post { refresh() }
        }
        override fun onKeyframeNeeded() { encoder?.requestKeyframe() }
        override fun onClientGone() = post("gone") {
            // A late gone for client A can run after B authed (A's release() and this post race
            // with B's register()): B is current and streaming, so leave everything running.
            if (server.clientConnected) return@post
            stopStatusTicker()
            releaseLocks()
            stopAudio()
            stopStreaming()
            // No PC left to turn it off (the preview may keep the camera running).
            controls?.takeIf { it.settings.torch }?.handle(JSONObject().put("cmd", "torch").put("on", false))
        }
        override fun helloJson(): JSONObject = hello

        override fun onAuthFailures(failures: Int, sharedUsed: Int, wrongCode: Boolean) {
            // Shown count: every wrong code since the service started, NOT reset by the owner's own
            // successful pairing (that would hide a stranger's guessing). [failures], which a success
            // does reset, and [sharedUsed], which it does not, are what AuthGate starts from after a restart.
            if (wrongCode) {
                failedPairings++
                if (!saveWrongCode(this@StreamService, failures, sharedUsed, System.currentTimeMillis())) {
                    log("saving the count of wrong codes failed")
                }
            } else resetPairingFailures(this@StreamService)
            main.post { refresh() }
        }

        override fun newPairingCode(): String {
            val next = rotatePairingCode(this@StreamService)
            code = next
            log("too many wrong pairing codes: new code shown on the phone")
            main.post { refresh() }
            return next
        }

        override fun onControl(msg: JSONObject) {
            try {
                when (val cmd = msg.optString("cmd")) {
                    "keyframe" -> encoder?.requestKeyframe()
                    "mic" -> if (msg.has("on")) {
                        val on = msg.optBoolean("on", true)
                        mic.set(on)
                        if (on && !sending.audio) main.post { pcWantsMic() }
                    } else log("CONTROL mic without 'on'; ignored")
                    else -> post("CONTROL $cmd") {
                        controls?.handle(msg) ?: log("CONTROL $cmd before the camera list was read; ignored")
                    }
                }
            } catch (t: Throwable) {
                log("onControl failed: $t")   // a throwing listener would drop the PC
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        code = pairingCode(this)
        allowOld = loadAllowOld(this)
        failedPairings = pairingFailures(this)
        cameraManager = getSystemService(CameraManager::class.java)
        sending = loadSending(this)
        usage = UsageLog(loadUsage(this), now = SystemClock::elapsedRealtime, wallNow = System::currentTimeMillis)
        orientationListener = object : OrientationEventListener(this) {
            // Main thread: quantised here so a busy control thread (encoder start) cannot delay it.
            override fun onOrientationChanged(degrees: Int) {
                if (firstReading) {
                    firstReading = false
                    log("first orientation reading $degrees")
                }
                if (held.onReading(degrees)) post("orientation") { onHeldChanged() }
            }
        }
        camera = CameraController(this, ::log) { why -> post("camera failure") { onStreamFailed("camera: $why", null) } }
        val gate = AuthGate(
            initialFailures = pairingFailures(this),
            initialUsed = sharedTriesUsed(this, System.currentTimeMillis()),
            startedAt = SystemClock.elapsedRealtime(),
        )
        pairedPcs = PairedPcs(PrefsPcStorage(prefs(this)), ::log)
        pairing = PairingSession(pairedPcs, { Build.MODEL }, SystemClock::elapsedRealtime, ::log)
        // elapsedRealtime also runs in deep sleep, so a wait ends when the PC was told that it ends.
        server = StreamServer(
            PORT, code, listener, ::log, gate = gate, clock = SystemClock::elapsedRealtime, allowOld = { allowOld }, pairing = pairing,
        )
        advertiser = Advertiser(this, ::log)
        wifi = WifiAddressWatcher(this) { main.post { refresh() } }
        tether = TetherAddressWatcher(this) { refresh() }
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "Streaming", NotificationManager.IMPORTANCE_LOW)
        )
        post("init") { readCameras() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (!foreground) {
            try {
                if (Build.VERSION.SDK_INT >= 29) {
                    // Started from the foreground Activity: microphone must be requested now (a while-in-use
                    // type cannot be added later from the background / screen off on Android 12+).
                    val micOk = Build.VERSION.SDK_INT >= 30 &&
                        checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
                    val type = ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or
                        (if (micOk) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0)
                    startForeground(NOTIFICATION_ID, notification(), type)
                } else {
                    startForeground(NOTIFICATION_ID, notification())
                }
            } catch (e: Exception) {   // e.g. CAMERA permission missing on Android 14
                log("startForeground failed: $e")
                stopSelf()
                return START_NOT_STICKY
            }
            foreground = true
            wifi.start()
            tether.start()
            post("server start") {
                server.identity = try {
                    PhoneIdentity.load(::log)   // the first time it makes the key: not on the main thread
                } catch (e: Exception) {
                    log("no TLS, making or reading the key failed: $e")
                    noTls = true
                    null
                }
                try {
                    server.start()
                    serverError = null
                    advertiser.start(PORT, tls = !noTls)
                } catch (e: Exception) {
                    serverError = "Port $PORT unavailable: ${e.message}"
                    log(serverError!!)
                }
                main.post { refresh() }
            }
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onDestroy() {
        foreground = false   // refresh() posted from now on must not re-post the notification
        if (usage.stop() != null) saveUsage(this, usage.history)
        wifi.stop()
        tether.stop()
        advertiser.stop()
        onStateChanged = null
        runSync("teardown") {
            server.stop()        // no more listener callbacks after this
            stopStatusTicker()
            releaseLocks()
            stopAudio()
            stopStreaming()
            preview = null
            camera.release()
        }
        ctlThread.quitSafely()
        super.onDestroy()
    }

    /** Shows the camera on [surface] (sized [previewSize]) until [detachPreview]. Main thread. */
    /**
     * Card 02 changed (the Activity has already persisted [next]). With a PC connected, the encoder
     * and the mic capture start or stop right away and the PC gets an extra STATUS saying so.
     */
    fun setSending(next: Sending) = post("sending") {
        val prev = sending
        if (next == prev) return@post
        sending = next
        log("sending video=${next.video} audio=${next.audio}")
        if (server.clientConnected) {
            if (next.video != prev.video) {
                if (next.video) {
                    fallback.newEpisode()   // like a new client: a fresh set of attempts
                    startStreaming()
                } else stopStreaming()
            }
            if (next.audio != prev.audio) if (next.audio) startAudio() else stopAudio()
            if (statusRunning) sendStatus()
        } else {
            applyCameraTargets()   // no PC: only the preview follows the camera switch
        }
        main.post { refresh() }
    }

    /** The Activity has already stored it. Off: a PC that is connected that way is cut off. */
    fun setAllowOld(on: Boolean) = post("allow old") {
        allowOld = on
        oldRefused = false
        if (!on) server.cutOld()
        main.post { refresh() }
    }

    fun attachPreview(surface: Surface) = runSync("attach") {
        preview = surface
        applyCameraTargets()
    }

    /** Stops drawing into the preview surface; returns once the camera no longer uses it. */
    fun detachPreview() = runSync("detach") {
        if (preview != null) {
            preview = null
            applyCameraTargets()
        }
    }

    // ---- control thread ----

    /** Sizes the H.264 encoder and camera [id] can stream (empty when unknown). */
    private fun h264Sizes(id: String): List<SizeCap> =
        cameras[id]?.let { it.codecSizes["h264"] ?: it.sizes }.orEmpty()

    private fun readCameras() {
        codecs = availableCodecs()
        val caps = withDefaultFirst(readCameraCaps(cameraManager, codecs, ::log))   // HELLO index 0 = default camera
        hello = helloJson(caps, codecs)
        cameras = caps.associateBy { it.id }
        cameraId = caps.firstOrNull()?.id ?: cameraId
        defaultCameraId = cameraId
        // Weak or software-only encoders may not offer 1080p: start with what this camera can stream.
        cameras[cameraId]?.let { c -> cfg = cfg.fitTo(c.codecSizes[cfg.codec] ?: c.sizes, codecs) ?: cfg }
        previewSize = previewSize(lensCharacteristics(cameraManager, cameraId), cfg)
        controls = ControlHandler(
            cameras[cameraId] ?: CameraCaps(cameraId),
            onSettings = { camera.applySettings(it); onCameraSettings(it) },
            restart = ::restartStream,
            config = { cfg },
            lookup = { cameras[it] },
            log = ::log,
            defaults = ::cameraDefaults,
        )
        log("hello=$hello camera=$cameraId preview=$previewSize")
        main.post { refresh() }
    }

    /**
     * Starts the encoder + camera for [cfg]. If the encoder cannot be built or started, falls back
     * per [fallback] (last good config, then defaults) and finally stays stopped. CONFIG is sent with
     * the config that actually ends up running, before the camera draws the first frame.
     */
    private fun startStreaming() {
        if (!sending.video) return
        encoder?.let {   // a replacing client authed: it only needs a fresh keyframe
            it.requestKeyframe()
            return
        }
        var next: StreamConfig? = cfg
        while (next != null) {
            if (startWith(next)) return
            next = fallback.failed(next)
            if (next != null) log("reverting to $next")
        }
        log("no stream config could start; staying stopped until the next client")
    }

    /** One attempt with [c]. True when the encoder is running and the camera was asked to feed it. */
    private fun startWith(c: StreamConfig): Boolean {
        val acc = CodecConfigAccumulator()   // touched only on this encoder's output thread
        var confirmed = false                // likewise
        val watch = StallWatch(SystemClock.elapsedRealtime())
        val enc = try {
            VideoEncoder(c, { key, pts, data, isConfig ->
                if (isConfig) {
                    server.setCodecConfig(acc.add(data))
                } else {
                    watch.frame(SystemClock.elapsedRealtime())
                    if (!confirmed) {
                        confirmed = true
                        post("confirm") { if (encoder?.cfg === c) fallback.succeeded(c) }
                    }
                    meter.onFrame(data.size, System.nanoTime())
                    server.sendVideo(key, pts, data)
                }
            }, ::log, { e -> post("encoder fatal") { onStreamFailed("encoder error ${e.diagnosticInfo}", c) } })
        } catch (e: Exception) {
            log("encoder create failed for $c: $e")
            return false
        }
        try {
            enc.start()
        } catch (e: Exception) {
            log("encoder start failed for $c: $e")
            enc.stop()   // release the codec, its surface and its thread
            return false
        }
        log("encoder ${enc.codecName} started for $c")
        cfg = c
        // No input has reached the encoder yet (the camera is attached below), so CONFIG still
        // precedes the first VIDEO, and it describes the config that is really running.
        server.setConfig(c.toJson(cameraId))
        encoder = enc
        encoderWatch = watch
        applyCameraTargets()
        main.post { refresh() }
        return true
    }

    /**
     * Async runtime failure of the running stream (camera session, fatal codec error). [failed] is
     * the config the failing encoder was started with, or null for "whatever is running now".
     */
    private fun onStreamFailed(why: String, failed: StreamConfig?) {
        val enc = encoder ?: return               // not streaming (e.g. preview-only camera failure)
        if (failed != null && enc.cfg !== failed) return   // stale report from an earlier encoder
        log("stream failed for ${enc.cfg}: $why")
        val next = fallback.failed(enc.cfg)
        stopStreaming()
        if (next == null) {
            log("no fallback config left; staying stopped until the next client")
            return
        }
        log("reverting to $next")
        cfg = next
        startStreaming()
    }

    /**
     * Mic runs only while a client is authed; skipped (video unaffected) without RECORD_AUDIO. On for
     * every new client, like the PC's checkbox. Android 11+ needs the microphone FGS type before
     * recording starts, so the foreground service is re-promoted to camera|microphone first.
     */
    private fun startAudio() {
        if (!sending.audio) return
        audio?.let {   // a replacing client keeps the running capture; mic state was just reset to on
            mic.attach(it::setEnabled)
            return
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            log("RECORD_AUDIO not granted; streaming without mic")
            return
        }
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                startForeground(
                    NOTIFICATION_ID, notification(),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
                )
            } catch (e: Exception) {
                log("startForeground(camera|microphone) failed: $e; streaming without mic")
                return
            }
        }
        val a = AudioCapture(server::sendAudio, ::log)
        if (!a.start()) return   // leave audio unset so a later client can retry
        audio = a
        mic.attach(a::setEnabled)
        main.post { refresh() }
    }

    private fun stopAudio() {
        val a = audio ?: return
        audio = null
        mic.detach()
        a.stop()
        main.post { refresh() }
    }

    /**
     * A running encoder that has produced nothing for [StallWatch.LIMIT_MS] (silent codec hang, no
     * onError) counts as a failed config: the fallback chain takes over as for any other failure.
     */
    private fun checkEncoderStall() {
        val enc = encoder ?: return
        val watch = encoderWatch ?: return
        if (watch.stalled(SystemClock.elapsedRealtime())) {
            onStreamFailed("${enc.codecName} produced no video for ${StallWatch.LIMIT_MS} ms", enc.cfg)
        }
    }

    private fun stopStreaming() {
        val enc = encoder ?: return
        encoder = null
        encoderWatch = null
        applyCameraTargets()             // camera stops drawing into the encoder surface first
        enc.stop()
        server.setCodecConfig(ByteArray(0))
        log("encoder stopped")
        main.post { refresh() }
    }

    /** Camera off in card 02 closes the camera completely, preview included. */
    private fun applyCameraTargets() {
        val targets = if (sending.video) listOfNotNull(encoder?.inputSurface, preview) else emptyList()
        if (targets.isEmpty()) camera.close() else camera.open(cameraId, targets, cfg.fps, Size2(cfg.width, cfg.height))
    }

    /**
     * Each client session starts like the PC's UI after HELLO: the default camera (HELLO index 0)
     * with default settings, pushed to the camera. The stream config is kept (CONFIG tells the PC
     * what runs); [restartStream] adapts it if the default camera cannot run it.
     */
    private fun resetCameraForNewClient() {
        val ctl = controls ?: return
        val def = cameras[defaultCameraId] ?: return
        ctl.reset(def)
        if (cameraId != def.id && !restartStream(cfg, def.id)) log("could not return to default camera ${def.id}")
    }

    /**
     * `stream` (new [next] on the current camera) or `switch_camera` (same config on [id]). Validates
     * against the target camera -- a switch adapts the config with [StreamConfig.fitTo] when the new
     * camera cannot do it as is -- then restarts the encoder only when needed (a bitrate change is
     * applied live). Camera settings are untouched here (the camera re-applies them to the new
     * session). False when rejected: nothing changed and CONFIG re-states what is really streaming.
     */
    private fun restartStream(next: StreamConfig, id: String): Boolean {
        val switching = id != cameraId
        if (!switching && next == cfg) {
            server.setConfig(cfg.toJson(cameraId))
            return true
        }
        val ch = lensCharacteristics(cameraManager, id)
        val chosen = if (switching) next.fitTo(sizeCaps(ch, next.mime), codecs)
                     else next.takeIf { it.validate(sizeCaps(ch, it.mime), codecs) == null }
        if (chosen == null) {
            log("rejecting ${if (switching) "switch to camera $id with" else "stream"} $next; keeping $cfg on $cameraId")
            server.setConfig(cfg.toJson(cameraId))   // tell the PC what is really streaming
            return false
        }
        val enc = encoder
        val bitrateOnly = !switching && chosen.copy(bitrateKbps = cfg.bitrateKbps) == cfg
        cfg = chosen
        if (switching) {
            cameraId = id
            previewSize = previewSize(ch, cfg)
            main.post { refresh() }
            sendRotationIfChanged()   // another sensor orientation / facing
        }
        when {
            enc != null && bitrateOnly -> {
                enc.setBitrate(chosen.bitrateKbps)
                server.setConfig(cfg.toJson(cameraId))
            }
            enc != null -> {
                stopStreaming()
                startStreaming()
            }
            else -> {
                server.setConfig(cfg.toJson(cameraId))
                if (switching) applyCameraTargets()   // preview follows the new camera
            }
        }
        log("stream config now $cfg on camera $cameraId")
        return true
    }

    // ---- locks and status (control thread) ----

    /**
     * Keeps CPU and Wi-Fi awake while a client streams (screen off, doze-ish power save). Idempotent;
     * released by [releaseLocks] on gone and on destroy. FULL_LOW_LATENCY only engages while the app is
     * foreground with the screen on, so on API 29+ a HIGH_PERF lock covers the screen-off case.
     */
    @Suppress("DEPRECATION")   // HIGH_PERF is deprecated on API 29+ but still the one that holds with the screen off
    private fun acquireLocks() {
        if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PhoneCam:stream").apply { setReferenceCounted(false) }
        }
        if (wifiLocks.isEmpty()) {
            val wm = applicationContext.getSystemService(WifiManager::class.java)
            val modes = if (Build.VERSION.SDK_INT >= 29)
                listOf(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, WifiManager.WIFI_MODE_FULL_HIGH_PERF)
            else listOf(WifiManager.WIFI_MODE_FULL_HIGH_PERF)
            wifiLocks = modes.map { wm.createWifiLock(it, "PhoneCam:stream").apply { setReferenceCounted(false) } }
        }
        try {
            wakeLock?.acquire()
            wifiLocks.forEach { it.acquire() }
        } catch (e: Exception) {
            log("acquiring locks failed: $e")
        }
    }

    private fun releaseLocks() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wifiLocks.forEach { if (it.isHeld) it.release() }
    }

    private fun startStatusTicker() {
        ctl.removeCallbacks(statusTick)
        if (!statusRunning) {
            firstReading = true
            if (orientationListener.canDetectOrientation()) orientationListener.enable()
            else log("no orientation sensor; STATUS carries no rotation")
        }
        statusRunning = true
        sentRotation = null
        ctl.post(statusTick)   // first STATUS right away, then every second
    }

    private fun stopStatusTicker() {
        ctl.removeCallbacks(statusTick)
        if (statusRunning) orientationListener.disable()
        statusRunning = false
    }

    private fun sendStatus() {
        val (fps, kbps) = meter.snapshot(System.nanoTime())
        val b = batteryInfo(registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)))
        if (b.tempC >= HOT_C) log("battery is hot: ${b.tempC} C")
        val rotation = currentRotation()
        val ctl = controls
        server.sendJson(MsgType.STATUS, statusJson(
            b, fps, kbps, rotation, video = encoder != null, audio = audio != null,
            focusSupported = ctl?.caps?.focusMinDiopters != null, focusDiopters = ctl?.settings?.focusDiopters?.toDouble(),
        ))
        sentRotation = rotation
    }

    /** STATUS `rotation` for the current camera and how the phone is held; null while unknown. */
    private fun currentRotation(): Int? {
        val caps = cameras[cameraId] ?: return null
        return held.rotation(caps.sensorOrientation, front = caps.facing == "front")
    }

    private fun onHeldChanged() {
        log("phone held at ${held.quadrant} deg; stream rotation ${currentRotation()}")
        sendRotationIfChanged()
    }

    /** Sends STATUS now (rather than at the next tick) when the PC's rotation would change. */
    private fun sendRotationIfChanged() {
        if (statusRunning && currentRotation() != sentRotation) {
            try { sendStatus() } catch (t: Throwable) { log("status send failed: $t") }
        }
    }

    // ---- helpers ----

    private fun post(what: String, block: () -> Unit) {
        ctl.post {
            try { block() } catch (t: Throwable) { log("$what failed: $t") }
        }
    }

    private fun runSync(what: String, block: () -> Unit) {
        if (Looper.myLooper() == ctlThread.looper) return block()
        val done = CountDownLatch(1)
        val posted = ctl.post {
            try { block() } catch (t: Throwable) { log("$what failed: $t") } finally { done.countDown() }
        }
        if (posted && !done.await(5, TimeUnit.SECONDS)) log("$what timed out")
    }

    /**
     * Main thread. The PC switched its "Phone microphone" on while card 02 has the mic off: switch it on
     * here too (stored, as if tapped), or, without the permission, let the Activity show the permission sheet.
     */
    private fun pcWantsMic() {
        if (sending.audio) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            val next = sending.with(audio = true)
            saveSending(this, next)
            setSending(next)
            micTurnedOnByPc = true
            log("mic switched on by the PC")
        } else {
            micRequested = true
            log("the PC asked for the mic: no permission yet, asking on the phone")
        }
        refresh()
    }

    /** The lens's closest focus in diopters (null: no manual focus) and its focus now (null: auto). */
    val focusMax: Double? get() = controls?.caps?.focusMinDiopters
    val focusDiopters: Float? get() = controls?.settings?.focusDiopters

    /** The phone's own Focus card (null = autofocus); the PC hears it in an extra STATUS. */
    fun setFocus(diopters: Float?) = post("focus") {
        val ctl = controls ?: return@post
        ctl.handle(JSONObject().put("cmd", "focus_distance").put("diopters", diopters?.toDouble() ?: JSONObject.NULL))
        if (statusRunning && server.clientConnected) sendStatus()
    }

    /** A camera opens with the focus it had last time (each lens remembers its own; none = autofocus). */
    private fun cameraDefaults(c: CameraCaps): CameraSettings {
        val s = CameraSettings.defaultsFor(c)
        val max = c.focusMinDiopters ?: return s
        return s.copy(focusDiopters = loadFocus(this, c.id)?.coerceIn(0f, max.toFloat()))
    }

    private var lastFocus: Pair<String, Float?>? = null   // control thread

    /** Control thread: remember the lens's focus and show it on the Focus card. */
    private fun onCameraSettings(s: CameraSettings) {
        val c = controls?.caps ?: return
        if (c.focusMinDiopters == null) return
        val now = c.id to s.focusDiopters
        if (now == lastFocus) return
        lastFocus = now
        saveFocus(this, c.id, s.focusDiopters)
        main.post { refresh() }
    }

    /** Main thread: update the notification and the bound Activity. */
    private fun refresh() {
        val connected = server.clientConnected
        if (usage.update(camera = connected && streaming, mic = connected && audio != null) != null) {
            saveUsage(this, usage.history)
        }
        if (foreground) getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, notification())
        onStateChanged?.invoke()
    }

    private fun notification(): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, StreamService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("${address ?: "USB cable only"}${if (allowOld) "  ·  code $code" else ""}")
            .setContentText(statusLine())
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(
                Notification.Action.Builder(Icon.createWithResource(this, android.R.drawable.ic_media_pause), "Stop", stop)
                    .build()
            )
            .build()
    }

    companion object {
        const val PORT = 4747
        const val ACTION_STOP = "dev.phonecam.STOP"
        private const val CHANNEL = "stream"
        private const val NOTIFICATION_ID = 1
        private const val STATUS_MS = 1000L

        fun log(msg: String) {
            Log.i(TAG, msg)
        }

        const val TAG = "PhoneCam"
    }
}
