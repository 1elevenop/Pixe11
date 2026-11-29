package dev.phonecam.camera

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToLong

/**
 * What one camera can do, read once from its CameraCharacteristics ([cameraCaps] in Capabilities.kt).
 * Pure data (no android types) so the control logic and the HELLO encoding are JVM-testable.
 *
 * HELLO fields are the ones the PC UI (pc/phonecam/controls.py) gates its widgets on; the rest are
 * only used phone-side to translate settings into capture requests.
 */
data class CameraCaps(
    val id: String,
    val facing: String = "back",
    /** Every size some codec can stream (union of [codecSizes]); what the PC offers in its size list. */
    val sizes: List<SizeCap> = emptyList(),
    /** Per codec ("h264", "hevc"): the sizes / max fps that codec's encoder and this camera can do. */
    val codecSizes: Map<String, List<SizeCap>> = emptyMap(),
    val zoomMin: Double = 1.0,
    val zoomMax: Double = 1.0,
    val torch: Boolean = false,
    val ois: Boolean = false,
    val eis: Boolean = false,
    val evMin: Int = 0,
    val evMax: Int = 0,
    val evStep: Double = 0.0,
    /** Preset AWB modes the camera offers ("auto", "daylight", ...). */
    val awbModes: Set<String> = setOf("auto"),
    /** AWB_MODE_OFF + MANUAL_POST_PROCESSING: Kelvin via colour-correction gains. */
    val manualWb: Boolean = false,
    /** Sensitivity range, only with MANUAL_SENSOR. */
    val isoRange: IntRange? = null,
    /** Advertised exposure-time range (capped at 1/30 s, the longest frame we stream), only with MANUAL_SENSOR. */
    val shutterNs: LongRange? = null,
    /** LENS_INFO_MINIMUM_FOCUS_DISTANCE when > 0 (null = fixed focus). */
    val focusMinDiopters: Double? = null,
    /** What the PC shows for this camera ("Tele 5×", "Front"); empty = the PC falls back to id + facing. */
    val label: String = "",
    /** Field of view as a 35 mm-equivalent focal length in mm (null = unknown); used to name lenses. */
    val focalEq35: Double? = null,
    // ---- phone-side only ----
    /** CONTROL_ZOOM_RATIO usable (API 30+ with CONTROL_ZOOM_RATIO_RANGE); else SCALER_CROP_REGION. */
    val zoomRatioControl: Boolean = false,
    val afAuto: Boolean = false,
    val afContinuousVideo: Boolean = false,
    val maxAfRegions: Int = 0,
    val maxAeRegions: Int = 0,
    val activeWidth: Int = 0,
    val activeHeight: Int = 0,
    /** SENSOR_ORIENTATION: clockwise degrees that turn the sensor image upright in natural orientation. */
    val sensorOrientation: Int = 90,
) {
    val zoomRange: ClosedFloatingPointRange<Double> get() = zoomMin..maxOf(zoomMin, zoomMax)
    val evRange: IntRange get() = evMin..maxOf(evMin, evMax)

    /** This camera's entry in HELLO `cameras`. Missing capabilities are explicit nulls, never absent keys. */
    fun toHelloJson(): JSONObject = JSONObject()
        .put("id", id)
        .put("facing", facing)
        .put("sizes", sizesJson(sizes))
        .put("codec_sizes", JSONObject().also { o -> codecSizes.forEach { (codec, s) -> o.put(codec, sizesJson(s)) } })
        .put("zoom", JSONArray().put(round3(zoomMin)).put(round3(zoomMax)))
        .put("torch", torch)
        .put("ois", ois)
        .put("eis", eis)
        .put("iso", isoRange?.let { JSONArray().put(it.first).put(it.last) } ?: JSONObject.NULL)
        .put("shutter_ns", shutterNs?.let { JSONArray().put(it.first).put(it.last) } ?: JSONObject.NULL)
        .put("focus_min_diopters", focusMinDiopters?.let { round3(it) } ?: JSONObject.NULL)
        .put("ev", JSONArray().put(evMin).put(evMax))
        .put("ev_step", (evStep * 10_000).roundToLong() / 10_000.0)
        .put("manual_wb", manualWb)
        .apply { if (label.isNotEmpty()) put("label", label) }

    private fun round3(v: Double) = (v * 1000).roundToLong() / 1000.0

    private fun sizesJson(s: List<SizeCap>) =
        JSONArray().also { a -> s.forEach { a.put(JSONArray().put(it.width).put(it.height).put(it.maxFps)) } }
}

/**
 * [cameras] with the phone's default camera (the first back camera) moved to the front, others in
 * their original order. HELLO lists them this way so the PC's camera combo index 0 is the camera the
 * phone starts (and resets to) on each client session.
 */
fun withDefaultFirst(cameras: List<CameraCaps>): List<CameraCaps> {
    val def = cameras.firstOrNull { it.facing == "back" } ?: return cameras
    return listOf(def) + cameras.filter { it !== def }
}

/** HELLO payload: `{"cameras":[...], "codecs":[...]}`. */
fun helloJson(cameras: List<CameraCaps>, codecs: List<String>): JSONObject = JSONObject()
    .put("cameras", JSONArray().also { a -> cameras.forEach { a.put(it.toHelloJson()) } })
    .put("codecs", JSONArray(codecs))
