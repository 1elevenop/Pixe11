package dev.phonecam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.hardware.camera2.CameraManager
import android.os.Binder
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.util.Log
import android.view.Surface
import dev.phonecam.camera.CameraController
import dev.phonecam.camera.Size2
import dev.phonecam.camera.availableCodecs
import dev.phonecam.camera.buildHello
import dev.phonecam.camera.previewSize
import dev.phonecam.camera.sizeCaps
import dev.phonecam.media.CodecConfigAccumulator
import dev.phonecam.media.ConfigFallback
import dev.phonecam.media.StreamConfig
import dev.phonecam.media.VideoEncoder
import dev.phonecam.net.ServerListener
import dev.phonecam.net.StreamServer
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
 * Battery: the encoder runs only while a client is authed; the camera runs while there is an encoder
 * or an attached preview.
 */
class StreamService : Service() {
    inner class LocalBinder : Binder() {
        val service: StreamService get() = this@StreamService
    }

    private val binder = LocalBinder()
    private val main = Handler(Looper.getMainLooper())
    private val ctlThread = HandlerThread("phonecam-control").apply { start() }
    private val ctl = Handler(ctlThread.looper)

    private lateinit var server: StreamServer
    private lateinit var camera: CameraController
    private lateinit var wifi: WifiAddressWatcher
    private lateinit var cameraManager: CameraManager
    private var foreground = false   // main thread

    lateinit var code: String
        private set

    // Control-thread confined.
    @Volatile private var cfg = StreamConfig()   // immutable; read by statusLine() on main
    private var cameraId = "0"
    private var codecs = listOf("h264")
    private var preview: Surface? = null
    private val fallback = ConfigFallback()

    @Volatile private var encoder: VideoEncoder? = null
    @Volatile private var hello = JSONObject()
    @Volatile private var serverError: String? = null

    /** Preview SurfaceView buffer size (16:9, <= 1080p); null until the camera list is read. */
    @Volatile var previewSize: Size2? = null
        private set

    /** Main-thread UI hook, invoked whenever anything shown by [statusLine] may have changed. */
    var onStateChanged: (() -> Unit)? = null

    val ip: String? get() = wifi.address
    val streaming: Boolean get() = encoder != null

    fun statusLine(): String = serverError ?: when {
        streaming -> "Streaming ${cfg.width}x${cfg.height} @ ${cfg.fps} fps"
        else -> "Waiting for PC"
    }

    private val listener = object : ServerListener {
        override fun onClientAuthed() = post("authed") {
            fallback.newEpisode()   // a fresh client gets a fresh set of attempts
            startStreaming()
        }
        override fun onKeyframeNeeded() { encoder?.requestKeyframe() }
        override fun onClientGone() = post("gone") { stopStreaming() }
        override fun helloJson(): JSONObject = hello

        override fun onControl(msg: JSONObject) {
            try {
                when (val cmd = msg.optString("cmd")) {
                    "keyframe" -> encoder?.requestKeyframe()
                    "stream" -> post("stream") { applyStream(msg) }
                    else -> log("CONTROL $cmd not handled yet")
                }
            } catch (t: Throwable) {
                log("onControl failed: $t")   // a throwing listener would drop the PC
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        code = pairingCode(this)
        cameraManager = getSystemService(CameraManager::class.java)
        camera = CameraController(this, ::log) { why -> post("camera failure") { onStreamFailed("camera: $why", null) } }
        server = StreamServer(PORT, code, listener, ::log)
        wifi = WifiAddressWatcher(this) { main.post { refresh() } }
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
                    startForeground(NOTIFICATION_ID, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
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
            post("server start") {
                try {
                    server.start()
                    serverError = null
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
        wifi.stop()
        onStateChanged = null
        runSync("teardown") {
            server.stop()        // no more listener callbacks after this
            stopStreaming()
            preview = null
            camera.release()
        }
        ctlThread.quitSafely()
        super.onDestroy()
    }

    /** Shows the camera on [surface] (sized [previewSize]) until [detachPreview]. Main thread. */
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

    private fun readCameras() {
        hello = buildHello(cameraManager, ::log)
        codecs = availableCodecs()
        val cams = hello.getJSONArray("cameras")
        val ids = (0 until cams.length()).map { cams.getJSONObject(it) }
        cameraId = (ids.firstOrNull { it.optString("facing") == "back" } ?: ids.firstOrNull())
            ?.optString("id") ?: cameraId
        previewSize = previewSize(cameraManager.getCameraCharacteristics(cameraId), cfg)
        log("hello=$hello camera=$cameraId preview=$previewSize")
        main.post { refresh() }
    }

    /**
     * Starts the encoder + camera for [cfg]. If the encoder cannot be built or started, falls back
     * per [fallback] (last good config, then defaults) and finally stays stopped. CONFIG is sent with
     * the config that actually ends up running, before the camera draws the first frame.
     */
    private fun startStreaming() {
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
        val enc = try {
            VideoEncoder(c, { key, pts, data, isConfig ->
                if (isConfig) {
                    server.setCodecConfig(acc.add(data))
                } else {
                    if (!confirmed) {
                        confirmed = true
                        post("confirm") { if (encoder?.cfg === c) fallback.succeeded(c) }
                    }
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
        server.setConfig(c.toJson())
        encoder = enc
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

    private fun stopStreaming() {
        val enc = encoder ?: return
        encoder = null
        applyCameraTargets()             // camera stops drawing into the encoder surface first
        enc.stop()
        server.setCodecConfig(ByteArray(0))
        log("encoder stopped")
        main.post { refresh() }
    }

    private fun applyCameraTargets() {
        val targets = listOfNotNull(encoder?.inputSurface, preview)
        if (targets.isEmpty()) camera.close() else camera.open(cameraId, targets, cfg.fps)
    }

    private fun applyStream(msg: JSONObject) {
        val next = cfg.merge(msg)
        if (next == cfg) {
            server.setConfig(cfg.toJson())
            return
        }
        val reason = next.validate(sizeCaps(cameraManager.getCameraCharacteristics(cameraId), next.mime), codecs)
        if (reason != null) {
            log("rejecting stream $next: $reason; keeping $cfg")
            server.setConfig(cfg.toJson())   // tell the PC what is really streaming
            return
        }
        val enc = encoder
        val bitrateOnly = next.copy(bitrateKbps = cfg.bitrateKbps) == cfg
        cfg = next
        if (enc != null && bitrateOnly) {
            enc.setBitrate(next.bitrateKbps)
            server.setConfig(cfg.toJson())
        } else if (enc != null) {
            stopStreaming()
            startStreaming()
        } else {
            server.setConfig(cfg.toJson())
        }
        log("stream config now $cfg")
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

    /** Main thread: update the notification and the bound Activity. */
    private fun refresh() {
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
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle("${ip ?: "No Wi-Fi"}:$PORT  ·  code $code")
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

        fun log(msg: String) {
            Log.i(TAG, msg)
        }

        const val TAG = "PhoneCam"
    }
}
