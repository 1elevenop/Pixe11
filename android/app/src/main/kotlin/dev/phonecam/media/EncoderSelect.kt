package dev.phonecam.media

/** Pure encoder-choice logic; the MediaCodecList glue lives in [Encoders]. */

/** Framework software codecs (pre-API-29 fallback for `MediaCodecInfo.isHardwareAccelerated`). */
fun isSoftwareCodecName(name: String): Boolean =
    name.startsWith("OMX.google.") || name.startsWith("c2.android.")

data class EncoderCandidate(val name: String, val hardware: Boolean, val supports: Boolean)

/**
 * The encoder to use, in platform order: when any hardware encoder exists for the type only hardware
 * ones are considered (a software H.264 encoder cannot keep up with 1080p+ on this class of phone);
 * otherwise the first software one. Null when none supports the requested config.
 */
fun pickEncoder(candidates: List<EncoderCandidate>): String? {
    val hw = candidates.filter { it.hardware }
    val pool = hw.ifEmpty { candidates }
    return pool.firstOrNull { it.supports }?.name
}

/**
 * MediaCodec may deliver SPS, PPS (and VPS) in one or several BUFFER_FLAG_CODEC_CONFIG buffers;
 * keyframes must be prefixed with all of them. One accumulator per encoder session.
 */
class CodecConfigAccumulator {
    var current: ByteArray = ByteArray(0)
        private set

    /** Appends one codec-config buffer and returns everything received so far. */
    fun add(buf: ByteArray): ByteArray {
        current += buf
        return current
    }
}
