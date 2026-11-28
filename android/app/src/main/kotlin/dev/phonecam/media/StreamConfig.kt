package dev.phonecam.media

import dev.phonecam.camera.STREAM_FPS
import dev.phonecam.camera.SizeCap
import org.json.JSONObject

/** What the encoder produces. Defaults: 1080p30 H.264 at 16 Mbit/s. */
data class StreamConfig(
    val width: Int = 1920,
    val height: Int = 1080,
    val fps: Int = 30,
    val bitrateKbps: Int = 16000,
    val codec: String = "h264",
) {
    val mime: String get() = mimeFor(codec)

    /** CONFIG message payload. */
    fun toJson(): JSONObject = JSONObject()
        .put("codec", codec)
        .put("width", width)
        .put("height", height)
        .put("fps", fps)
        .put("bitrate_kbps", bitrateKbps)

    /** This config with the fields present in a `stream` CONTROL message applied. Never throws. */
    fun merge(msg: JSONObject): StreamConfig = StreamConfig(
        width = msg.optInt("width", width),
        height = msg.optInt("height", height),
        fps = msg.optInt("fps", fps),
        bitrateKbps = msg.optInt("bitrate_kbps", bitrateKbps),
        codec = msg.optString("codec", codec).ifEmpty { codec },
    )

    /** Null when streamable with [sizes] (from HELLO) and [codecs]; otherwise why not. */
    fun validate(sizes: List<SizeCap>, codecs: List<String>): String? {
        if (codec !in codecs) return "codec $codec not available (have $codecs)"
        if (fps !in STREAM_FPS) return "fps $fps not in $STREAM_FPS"
        if (bitrateKbps !in MIN_KBPS..MAX_KBPS) return "bitrate $bitrateKbps kbps not in $MIN_KBPS..$MAX_KBPS"
        val cap = sizes.firstOrNull { it.width == width && it.height == height }
            ?: return "size ${width}x$height not supported"
        if (fps > cap.maxFps) return "${width}x$height supports at most ${cap.maxFps} fps"
        return null
    }

    companion object {
        const val MIN_KBPS = 4000
        const val MAX_KBPS = 50000

        fun mimeFor(codec: String): String = if (codec == "hevc") "video/hevc" else "video/avc"
    }
}
