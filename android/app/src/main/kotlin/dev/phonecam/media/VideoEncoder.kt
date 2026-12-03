package dev.phonecam.media

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.view.Surface
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Surface-input H.264/HEVC encoder in async mode. Output is drained on a dedicated HandlerThread and
 * handed to [sink] (on that thread) as one buffer per call: codec-config buffers (SPS/PPS/VPS) with
 * `isConfig = true`, then access units. [sink] must not block for long.
 *
 * Settings: hardware encoder, H.264 High (HEVC Main) at the codec's highest level for that profile,
 * VBR (CBR fallback), keyframe every 2 s, realtime priority + low latency where supported. If
 * configure() rejects the optional keys it is retried without them, then without profile/level.
 *
 * Lifecycle: construct (configures, creates [inputSurface]) -> [start] -> [stop] (idempotent; releases
 * the codec, the surface and the thread). The camera must stop drawing into [inputSurface] before
 * [stop]. [requestKeyframe] / [setBitrate] may be called from any thread and are no-ops once stopped.
 *
 * @throws IllegalStateException from the constructor when no encoder can take [cfg].
 */
class VideoEncoder(
    val cfg: StreamConfig,
    private val sink: (keyframe: Boolean, ptsUs: Long, data: ByteArray, isConfig: Boolean) -> Unit,
    private val log: (String) -> Unit = {},
    /** Fatal (non-recoverable, non-transient) codec error, on the encoder thread. */
    private val onFatal: (MediaCodec.CodecException) -> Unit = {},
) {
    private val thread = HandlerThread("phonecam-encoder").apply { start() }
    private val handler = Handler(thread.looper)
    private val lock = Any()
    private var released = false   // guarded by lock; no codec calls once true

    private val codec: MediaCodec
    val inputSurface: Surface
    val codecName: String

    private val callback = object : MediaCodec.Callback() {
        override fun onInputBufferAvailable(mc: MediaCodec, index: Int) = Unit   // surface input

        override fun onOutputBufferAvailable(mc: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
            val data = synchronized(lock) {
                if (released) return
                try {
                    val buf = mc.getOutputBuffer(index)
                    val out = if (buf != null && info.size > 0) {
                        buf.position(info.offset)
                        buf.limit(info.offset + info.size)
                        ByteArray(info.size).also { buf.get(it) }
                    } else null
                    mc.releaseOutputBuffer(index, false)
                    out
                } catch (e: IllegalStateException) {
                    null
                }
            } ?: return
            val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
            val key = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
            try {
                sink(key, info.presentationTimeUs, data, isConfig)
            } catch (e: Exception) {
                log("encoder sink threw: $e")
            }
        }

        override fun onError(mc: MediaCodec, e: MediaCodec.CodecException) {
            log("encoder error: ${e.diagnosticInfo} recoverable=${e.isRecoverable} transient=${e.isTransient}")
            if (!e.isRecoverable && !e.isTransient) {
                try { onFatal(e) } catch (t: Exception) { log("encoder onFatal threw: $t") }
            }
        }

        override fun onOutputFormatChanged(mc: MediaCodec, format: MediaFormat) {
            log("encoder output format: $format")
        }
    }

    init {
        var mc: MediaCodec? = null
        try {
            val info = Encoders.find(cfg.mime, cfg.width, cfg.height, cfg.fps)
                ?: throw IllegalStateException("no encoder for $cfg")
            codecName = info.name
            mc = configure(info)
            inputSurface = mc.createInputSurface()
            codec = mc
        } catch (e: Exception) {
            mc?.release()
            thread.quitSafely()
            throw e
        }
    }

    private fun configure(info: MediaCodecInfo): MediaCodec {
        val attempts = listOf(true to true, false to true, false to false)   // (lowLatency, profile)
        var last: Exception? = null
        for ((lowLatency, profile) in attempts) {
            val fmt = format(info, lowLatency, profile)
            val mc = MediaCodec.createByCodecName(info.name)
            try {
                mc.setCallback(callback, handler)
                mc.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                log("encoder ${info.name} configured: $fmt")
                return mc
            } catch (e: Exception) {
                log("encoder ${info.name} rejected $fmt: $e")
                last = e
                mc.release()
            }
        }
        throw IllegalStateException("could not configure ${info.name} for $cfg", last)
    }

    private fun format(info: MediaCodecInfo, lowLatency: Boolean, profile: Boolean): MediaFormat {
        val caps = info.getCapabilitiesForType(cfg.mime)
        val f = MediaFormat.createVideoFormat(cfg.mime, cfg.width, cfg.height)
        f.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
        // Weak encoders cap the bitrate below what the PC may ask for; give them what they can do.
        val wantedBps = cfg.bitrateKbps * 1000
        val bps = caps.videoCapabilities?.bitrateRange?.clamp(wantedBps) ?: wantedBps
        if (bps != wantedBps) log("encoder ${info.name} bitrate $wantedBps -> $bps (its limit)")
        f.setInteger(MediaFormat.KEY_BIT_RATE, bps)
        f.setInteger(MediaFormat.KEY_FRAME_RATE, cfg.fps)
        f.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 2)
        val enc = caps.encoderCapabilities
        val vbr = MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR
        val cbr = MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR
        when {
            enc?.isBitrateModeSupported(vbr) == true -> f.setInteger(MediaFormat.KEY_BITRATE_MODE, vbr)
            enc?.isBitrateModeSupported(cbr) == true -> f.setInteger(MediaFormat.KEY_BITRATE_MODE, cbr)
        }
        if (profile) {
            val wanted = if (cfg.codec == "hevc") MediaCodecInfo.CodecProfileLevel.HEVCProfileMain
            else MediaCodecInfo.CodecProfileLevel.AVCProfileHigh
            // Older ACodec rejects a profile without a level, so pair it with the codec's best level.
            val level = caps.profileLevels.filter { it.profile == wanted }.maxOfOrNull { it.level }
            if (level != null) {
                f.setInteger(MediaFormat.KEY_PROFILE, wanted)
                f.setInteger(MediaFormat.KEY_LEVEL, level)
            } else {
                log("encoder ${info.name} lacks profile $wanted; using its default")
            }
        }
        if (lowLatency) {
            f.setInteger(MediaFormat.KEY_PRIORITY, 0)   // realtime
            f.setInteger(MediaFormat.KEY_LATENCY, 1)
            if (Build.VERSION.SDK_INT >= 29) f.setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            if (Build.VERSION.SDK_INT >= 30 &&
                caps.isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency)
            ) {
                f.setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
            }
        }
        return f
    }

    fun start() {
        synchronized(lock) { check(!released) { "encoder stopped" } }
        codec.start()
    }

    fun requestKeyframe() = setParam(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0)

    fun setBitrate(kbps: Int) {
        val range = try {
            codec.codecInfo.getCapabilitiesForType(cfg.mime).videoCapabilities?.bitrateRange
        } catch (e: Exception) {
            null
        }
        setParam(MediaCodec.PARAMETER_KEY_VIDEO_BITRATE, range?.clamp(kbps * 1000) ?: (kbps * 1000))
    }

    private fun setParam(key: String, value: Int) {
        // Not under [lock]: a wedged codec must not also block [stop] (a call racing release throws ISE).
        synchronized(lock) { if (released) return }
        try {
            codec.setParameters(Bundle().apply { putInt(key, value) })
        } catch (e: IllegalStateException) {
            log("encoder setParameters($key) failed: $e")
        }
    }

    fun stop() {
        synchronized(lock) {
            if (released) return
            released = true
        }
        // A wedged MediaTek encoder never returns from stop(); bound the wait so the caller (the
        // service's control thread, which also runs audio and STATUS) is not frozen with it.
        val done = CountDownLatch(1)
        Thread({
            try { codec.stop() } catch (e: Exception) { log("encoder stop: $e") }
            try { codec.release() } catch (e: Exception) { log("encoder release: $e") }
            done.countDown()
        }, "phonecam-encoder-stop").apply { isDaemon = true; start() }
        if (!done.await(STOP_TIMEOUT_MS, TimeUnit.MILLISECONDS)) {
            log("encoder $codecName did not stop within $STOP_TIMEOUT_MS ms; abandoning it")
        }
        inputSurface.release()
        thread.quitSafely()
        thread.join(1000)
    }

    private companion object {
        const val STOP_TIMEOUT_MS = 2000L
    }
}
