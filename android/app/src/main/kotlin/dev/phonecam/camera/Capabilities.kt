package dev.phonecam.camera

import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.media.MediaCodec
import android.os.Build
import android.util.Size
import android.view.SurfaceHolder
import dev.phonecam.media.Encoders
import dev.phonecam.media.StreamConfig
import org.json.JSONObject

/** HELLO capabilities (see [CameraCaps.toHelloJson]) for every camera usable for normal capture. */
fun buildHello(manager: CameraManager, log: (String) -> Unit = {}): JSONObject {
    val codecs = availableCodecs()
    return helloJson(withDefaultFirst(readCameraCaps(manager, codecs, log)), codecs)
}

/**
 * [CameraCaps] of every backward-compatible camera, then the hidden lenses of logical multi-cameras
 * that are not public cameras themselves ("0:7"; see [LensId]). A camera whose characteristics fail
 * is skipped. Phones without logical multi-cameras list exactly their public cameras.
 */
fun readCameraCaps(manager: CameraManager, codecs: List<String>, log: (String) -> Unit = {}): List<CameraCaps> {
    val public = publicCameraCaps(manager, codecs, log)
    return labelLenses(withDefaultFirst(public), hiddenLensCaps(manager, public.map { it.id }, codecs, log))
}

/** For a camera id from HELLO: a hidden lens's caps for "0:7", the camera's own otherwise. */
fun capsFor(id: String, ch: CameraCharacteristics, codecs: List<String> = availableCodecs()): CameraCaps =
    if (LensId.parse(id).physical != null) lensCaps(id, ch, codecs) else cameraCaps(id, ch, codecs)

/**
 * A hidden lens streamed through its logical camera: its own sizes and controls, but no zoom and
 * no metering regions yet (zoom and regions are the logical camera's, in its coordinates).
 */
fun lensCaps(id: String, ch: CameraCharacteristics, codecs: List<String> = availableCodecs()): CameraCaps =
    cameraCaps(id, ch, codecs).copy(zoomMin = 1.0, zoomMax = 1.0, zoomRatioControl = false,
        maxAfRegions = 0, maxAeRegions = 0, activeWidth = 0, activeHeight = 0)

private fun hiddenLensCaps(manager: CameraManager, publicIds: List<String>, codecs: List<String>,
                           log: (String) -> Unit): List<CameraCaps> {
    if (Build.VERSION.SDK_INT < 28) return emptyList()
    val out = mutableListOf<CameraCaps>()
    for (logical in publicIds) {
        val ch = try { manager.getCameraCharacteristics(logical) } catch (e: Exception) { continue }
        val caps = ch.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)?.toSet().orEmpty()
        if (CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_LOGICAL_MULTI_CAMERA !in caps) continue
        for (physical in ch.physicalCameraIds) {
            if (physical in publicIds) continue
            val id = "$logical:$physical"
            try {
                val pch = manager.getCameraCharacteristics(physical)
                out += lensCaps(id, pch, codecs).also {
                    log("lens $id: focal=${pch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.toList()} caps=$it")
                }
            } catch (e: Exception) {
                log("lens $id skipped: $e")
            }
        }
    }
    return out
}

private fun publicCameraCaps(manager: CameraManager, codecs: List<String>, log: (String) -> Unit): List<CameraCaps> =
    manager.cameraIdList.mapNotNull { id ->
        try {
            val ch = manager.getCameraCharacteristics(id)
            if (!isBackwardCompatible(ch)) return@mapNotNull null
            cameraCaps(id, ch, codecs).also {
                log("camera $id: sensorOrientation=${ch.get(CameraCharacteristics.SENSOR_ORIENTATION)} " +
                    "aeRanges=${aeRanges(ch)} caps=$it")
            }
        } catch (e: Exception) {
            log("camera $id skipped: $e")
            null
        }
    }

/**
 * Reads one camera's controls. Sizes are those [sizeCaps] keeps per codec in [codecs] (both the camera
 * and that codec's encoder support them); `sizes` is their union. On the Redmi Note 8 Pro the MTK AVC
 * encoder reports level 4.1 (no 2160p, no 1080p60) while the HEVC one reports 5.1 High, so 2160p30 is
 * only reachable with HEVC -- the reason sizes are per codec. ISO/shutter need MANUAL_SENSOR; manual Kelvin needs AWB_MODE_OFF and
 * MANUAL_POST_PROCESSING. The advertised shutter range stops at 1/30 s, the longest frame we stream.
 */
fun cameraCaps(id: String, ch: CameraCharacteristics, codecs: List<String> = availableCodecs()): CameraCaps {
    val capabilities = ch.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES)?.toSet().orEmpty()
    val manualSensor = CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_SENSOR in capabilities
    val manualPost = CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_POST_PROCESSING in capabilities
    val awb = ch.get(CameraCharacteristics.CONTROL_AWB_AVAILABLE_MODES)?.toSet().orEmpty()
    val af = ch.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)?.toSet().orEmpty()
    val active = ch.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
    val ratioRange = if (Build.VERSION.SDK_INT >= 30) ch.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE) else null
    val maxDigital = ch.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM) ?: 1f
    val ev = ch.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE)
    val evStep = ch.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_STEP)
    val iso = ch.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE)
    val exposure = ch.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE)
    val minFocus = ch.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f
    val codecSizes = codecs.associateWith { sizeCaps(ch, StreamConfig.mimeFor(it)) }
    return CameraCaps(
        id = id,
        facing = facing(ch),
        sizes = mergeSizeCaps(codecSizes.values),
        codecSizes = codecSizes,
        zoomMin = (ratioRange?.lower ?: 1f).toDouble(),
        zoomMax = (ratioRange?.upper ?: maxDigital.coerceAtLeast(1f)).toDouble(),
        torch = ch.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true,
        ois = ch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION)
            ?.contains(CameraMetadata.LENS_OPTICAL_STABILIZATION_MODE_ON) == true,
        eis = ch.get(CameraCharacteristics.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES)
            ?.contains(CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_ON) == true,
        evMin = ev?.lower ?: 0,
        evMax = ev?.upper ?: 0,
        evStep = evStep?.toDouble() ?: 0.0,
        awbModes = AWB_MODES.filterValues { it in awb }.keys,
        manualWb = CameraMetadata.CONTROL_AWB_MODE_OFF in awb && manualPost,
        isoRange = if (manualSensor && iso != null) iso.lower..iso.upper else null,
        shutterNs = if (manualSensor && exposure != null && exposure.lower > 0)
            exposure.lower..exposure.upper.coerceIn(exposure.lower, MAX_ADVERTISED_EXPOSURE_NS) else null,
        focusMinDiopters = minFocus.takeIf { it > 0f }?.toDouble(),
        focalEq35 = focalEq35(ch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull(),
            ch.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)?.let { it.width to it.height }),
        zoomRatioControl = ratioRange != null,
        afAuto = CameraMetadata.CONTROL_AF_MODE_AUTO in af,
        afContinuousVideo = CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO in af,
        maxAfRegions = ch.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AF) ?: 0,
        maxAeRegions = ch.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AE) ?: 0,
        activeWidth = active?.width() ?: 0,
        activeHeight = active?.height() ?: 0,
        sensorOrientation = ch.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90,
    )
}

/** Protocol WB preset -> CONTROL_AWB_MODE. */
val AWB_MODES: Map<String, Int> = mapOf(
    "auto" to CameraMetadata.CONTROL_AWB_MODE_AUTO,
    "daylight" to CameraMetadata.CONTROL_AWB_MODE_DAYLIGHT,
    "cloudy" to CameraMetadata.CONTROL_AWB_MODE_CLOUDY_DAYLIGHT,
    "incandescent" to CameraMetadata.CONTROL_AWB_MODE_INCANDESCENT,
    "fluorescent" to CameraMetadata.CONTROL_AWB_MODE_FLUORESCENT,
)

private const val MAX_ADVERTISED_EXPOSURE_NS = 33_333_333L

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
