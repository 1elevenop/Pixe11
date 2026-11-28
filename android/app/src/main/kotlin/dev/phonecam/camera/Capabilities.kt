package dev.phonecam.camera

import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.media.MediaCodec
import android.util.Size
import android.view.SurfaceHolder
import dev.phonecam.media.Encoders
import dev.phonecam.media.StreamConfig
import org.json.JSONArray
import org.json.JSONObject

/**
 * HELLO capabilities: `{"cameras":[{"id","facing","sizes":[[w,h,maxFps],...]}], "codecs":[...]}`.
 * Only cameras usable for normal capture are listed; sizes are those [streamSizeCaps] keeps for the
 * H.264 encoder. Task 12 extends this.
 */
fun buildHello(manager: CameraManager, log: (String) -> Unit = {}): JSONObject {
    val cameras = JSONArray()
    for (id in manager.cameraIdList) {
        try {
            val ch = manager.getCameraCharacteristics(id)
            if (!isBackwardCompatible(ch)) continue
            val sizes = JSONArray()
            sizeCaps(ch, "video/avc").forEach { sizes.put(JSONArray().put(it.width).put(it.height).put(it.maxFps)) }
            cameras.put(JSONObject().put("id", id).put("facing", facing(ch)).put("sizes", sizes))
            log("camera $id: facing=${facing(ch)} sensorOrientation=${ch.get(CameraCharacteristics.SENSOR_ORIENTATION)} " +
                "aeRanges=${aeRanges(ch)} sizes=$sizes")
        } catch (e: Exception) {
            log("camera $id skipped: $e")
        }
    }
    return JSONObject().put("cameras", cameras).put("codecs", JSONArray(availableCodecs()))
}

/** Codecs the phone can stream: h264 always, hevc when a hardware HEVC encoder exists. */
fun availableCodecs(): List<String> =
    if (Encoders.hasHardware(StreamConfig.mimeFor("hevc"))) listOf("h264", "hevc") else listOf("h264")

/** Protocol sizes this camera can feed to the [mime] encoder, with their max fps. */
fun sizeCaps(ch: CameraCharacteristics, mime: String): List<SizeCap> {
    val map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return emptyList()
    val cameraSizes = map.getOutputSizes(MediaCodec::class.java)?.map { Size2(it.width, it.height) } ?: return emptyList()
    return streamSizeCaps(
        cameraSizes,
        aeRanges(ch),
        minFrameDurationNs = { map.getOutputMinFrameDuration(MediaCodec::class.java, Size(it.width, it.height)) },
        encoderSupports = { s, fps -> Encoders.find(mime, s.width, s.height, fps) != null },
    )
}

fun aeRanges(ch: CameraCharacteristics): List<IntRange> =
    ch.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.map { it.lower..it.upper }.orEmpty()

/** Preview output size for a SurfaceView showing a [cfg]-shaped stream, or null. */
fun previewSize(ch: CameraCharacteristics, cfg: StreamConfig): Size2? {
    val map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return null
    val sizes = map.getOutputSizes(SurfaceHolder::class.java)?.map { Size2(it.width, it.height) } ?: return null
    return choosePreviewSize(sizes, cfg.width, cfg.height)
}

fun facing(ch: CameraCharacteristics): String = when (ch.get(CameraCharacteristics.LENS_FACING)) {
    CameraMetadata.LENS_FACING_FRONT -> "front"
    CameraMetadata.LENS_FACING_EXTERNAL -> "external"
    else -> "back"
}

private fun isBackwardCompatible(ch: CameraCharacteristics): Boolean =
    ch.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)
        ?.contains(CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_BACKWARD_COMPATIBLE) == true
