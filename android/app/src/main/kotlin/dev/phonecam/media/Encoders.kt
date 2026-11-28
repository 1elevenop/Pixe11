package dev.phonecam.media

import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build

/** MediaCodecList queries (hardware-preferring), cached for the process. Thread-safe. */
object Encoders {
    private val infos: List<MediaCodecInfo> by lazy {
        MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos.filter {
            it.isEncoder && !(Build.VERSION.SDK_INT >= 29 && it.isAlias)
        }
    }

    private fun isHardware(info: MediaCodecInfo): Boolean =
        if (Build.VERSION.SDK_INT >= 29) info.isHardwareAccelerated else !isSoftwareCodecName(info.name)

    private fun handles(info: MediaCodecInfo, mime: String) =
        info.supportedTypes.any { it.equals(mime, ignoreCase = true) }

    private fun supports(info: MediaCodecInfo, mime: String, w: Int, h: Int, fps: Int): Boolean = try {
        info.getCapabilitiesForType(mime).videoCapabilities?.areSizeAndRateSupported(w, h, fps.toDouble()) == true
    } catch (e: IllegalArgumentException) {
        false
    }

    /** The encoder for [mime] at w x h @ fps, per [pickEncoder]; null when none can do it. */
    fun find(mime: String, w: Int, h: Int, fps: Int): MediaCodecInfo? {
        val cands = infos.filter { handles(it, mime) }
        val name = pickEncoder(cands.map { EncoderCandidate(it.name, isHardware(it), supports(it, mime, w, h, fps)) })
        return cands.firstOrNull { it.name == name }
    }

    fun hasHardware(mime: String): Boolean = infos.any { handles(it, mime) && isHardware(it) }
}
