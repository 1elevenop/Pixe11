package dev.phonecam.camera

import kotlin.math.ln
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * The user-controlled camera state, already clamped to the camera's [CameraCaps] by [ControlHandler].
 * Immutable and free of android types; [CameraController.applySettings] translates it into
 * CaptureRequest keys (see the pure helpers below for the non-trivial parts).
 */
data class CameraSettings(
    val zoomRatio: Float = 1f,
    val torch: Boolean = false,
    val afLock: Boolean = false,
    val aeLock: Boolean = false,
    /** Tap point, normalised 0..1 in the stream frame; sets AE/AF regions and selects tap-to-focus. */
    val focusPoint: Pair<Float, Float>? = null,
    /** Bumped per tap so a repeated tap at the same point still re-triggers AF. */
    val focusTriggerId: Int = 0,
    val evIndex: Int = 0,
    /** auto | daylight | cloudy | incandescent | fluorescent | manual */
    val awbMode: String = "auto",
    /** Only with awbMode == "manual". */
    val kelvin: Int? = null,
    val iso: Int? = null,
    val shutterNs: Long? = null,
    /** Manual focus distance; null = autofocus. */
    val focusDiopters: Float? = null,
    /** Off by default, like the PC's checkbox and the RECORD template. */
    val stabilization: Boolean = false,
) {
    companion object {
        /** Defaults for a freshly selected camera. */
        fun defaultsFor(caps: CameraCaps) = CameraSettings(zoomRatio = 1.0.coerceIn(caps.zoomRange).toFloat())
    }
}

/** The protocol's preset white-balance modes (`wb{mode}` besides "manual"). */
val WB_PRESETS = setOf("auto", "daylight", "cloudy", "incandescent", "fluorescent")

/** LENS_OPTICAL_STABILIZATION_MODE / CONTROL_VIDEO_STABILIZATION_MODE on (true) or off; null = key not set. */
data class StabilizationModes(val ois: Boolean?, val eis: Boolean?)

/**
 * Stabilization request modes: when [on], OIS if the camera has it, else EIS -- never both (Android
 * advises against combining them, and EIS crops the frame and adds latency). When off, every
 * available mode is explicitly OFF.
 */
fun stabilizationFor(on: Boolean, caps: CameraCaps) = StabilizationModes(
    ois = if (caps.ois) on else null,
    eis = if (caps.eis) on && !caps.ois else null,
)

enum class AfMode { OFF, AUTO, CONTINUOUS_VIDEO }

enum class AfTrigger { START, CANCEL }

/**
 * AF mode a settings value asks for, before looking at the camera: manual focus distance -> OFF;
 * a tap point -> AUTO (one scan at the point per tap, then the lens holds there); otherwise
 * CONTINUOUS_VIDEO.
 */
fun afModeOf(s: CameraSettings): AfMode = when {
    s.focusDiopters != null -> AfMode.OFF
    s.focusPoint != null -> AfMode.AUTO
    else -> AfMode.CONTINUOUS_VIDEO
}

/** The AF mode to put in the request on this camera, or null to leave the template's (fixed focus). */
fun afModeFor(s: CameraSettings, caps: CameraCaps): AfMode? {
    if (caps.focusMinDiopters == null) return null
    return when (afModeOf(s)) {
        AfMode.OFF -> AfMode.OFF
        AfMode.AUTO -> if (caps.afAuto) AfMode.AUTO else if (caps.afContinuousVideo) AfMode.CONTINUOUS_VIDEO else null
        AfMode.CONTINUOUS_VIDEO -> if (caps.afContinuousVideo) AfMode.CONTINUOUS_VIDEO else null
    }
}

/**
 * One-shot AF trigger to send when the applied settings go from [prev] to [next] (a new session
 * starts from `CameraSettings()`):
 * - START on a new tap (AUTO mode: scan at the point, then hold);
 * - START when AF lock turns on in CONTINUOUS_VIDEO (locks focus where it is);
 * - CANCEL when AF lock turns off (continuous scanning resumes).
 */
fun afTriggerFor(prev: CameraSettings, next: CameraSettings): AfTrigger? {
    val mode = afModeOf(next)
    val prevMode = afModeOf(prev)
    return when {
        mode == AfMode.OFF -> null
        mode == AfMode.AUTO && (next.focusTriggerId != prev.focusTriggerId || prevMode != AfMode.AUTO) -> AfTrigger.START
        prev.afLock && !next.afLock -> AfTrigger.CANCEL
        next.afLock && mode == AfMode.CONTINUOUS_VIDEO && (!prev.afLock || prevMode != mode) -> AfTrigger.START
        else -> null
    }
}

data class ManualExposure(val iso: Int, val exposureNs: Long, val frameDurationNs: Long)

/**
 * Manual exposure (AE_MODE_OFF) when either [iso] or [shutterNs] is set, else null (AE on).
 * The unset one comes from the last auto-exposed frame ([autoIso] / [autoExposureNs]) so the image
 * does not jump; with no auto frame seen yet ISO falls back to the geometric middle of its range
 * and exposure to half a frame. Exposure is capped at one frame (1/[fps]) and the frame duration is
 * pinned to 1/[fps], so manual exposure never lowers the stream frame rate.
 */
fun resolveManualExposure(
    iso: Int?,
    shutterNs: Long?,
    isoRange: IntRange,
    shutterRange: LongRange,
    fps: Int,
    autoIso: Int?,
    autoExposureNs: Long?,
): ManualExposure? {
    if (iso == null && shutterNs == null) return null
    val frame = 1_000_000_000L / fps.coerceAtLeast(1)
    val isoMid = sqrt(isoRange.first.toDouble() * isoRange.last).roundToInt()
    val s = (iso ?: autoIso ?: isoMid).coerceIn(isoRange)
    val e = (shutterNs ?: autoExposureNs ?: (frame / 2)).coerceIn(shutterRange).coerceAtMost(frame)
    return ManualExposure(s, e, frame)
}

/** Manual-WB Kelvin that reproduces the camera's own auto-WB gains (the PC slider's default). */
const val KELVIN_REFERENCE = 5500
val KELVIN_RANGE = 2000..10000

/**
 * COLOR_CORRECTION_GAINS [R, G_even, G_odd, B] for a scene lit at [kelvin].
 *
 * Approximation: Tanner Helland's fit of the blackbody colour gives the light's sRGB tint at
 * [kelvin] and at [KELVIN_REFERENCE]; each channel is scaled by tint(ref)/tint(kelvin) (green
 * normalised to 1, each ratio bounded to 0.25..4), so warm light gets less red and more blue.
 * The result multiplies [base] -- the camera's last auto-WB gains, which carry the sensor's own
 * channel balance -- or unit gains when none were seen. At [KELVIN_REFERENCE] the output is [base].
 */
fun kelvinToGains(kelvin: Int, base: FloatArray?): FloatArray {
    val ref = blackbodyRgb(KELVIN_REFERENCE)
    val t = blackbodyRgb(kelvin.coerceIn(KELVIN_RANGE))
    val g = ref[1] / t[1]
    val r = (ref[0] / t[0] / g).coerceIn(0.25, 4.0).toFloat()
    val b = (ref[2] / t[2] / g).coerceIn(0.25, 4.0).toFloat()
    val bb = base ?: floatArrayOf(1f, 1f, 1f, 1f)
    return floatArrayOf(bb[0] * r, bb[1], bb[2], bb[3] * b)
}

/** sRGB (0..255, each >= 1) of a blackbody at [kelvin] (Tanner Helland's curve fit). */
private fun blackbodyRgb(kelvin: Int): DoubleArray {
    val t = kelvin / 100.0
    val r = if (t <= 66) 255.0 else 329.698727446 * (t - 60).pow(-0.1332047592)
    val g = if (t <= 66) 99.4708025861 * ln(t) - 161.1195681661 else 288.1221695283 * (t - 60).pow(-0.0755148492)
    val b = when {
        t >= 66 -> 255.0
        t <= 19 -> 0.0
        else -> 138.5177312231 * ln(t - 10) - 305.0447927307
    }
    return doubleArrayOf(r, g, b).map { it.coerceIn(1.0, 255.0) }.toDoubleArray()
}

/** Pure rectangle (android.graphics.Rect is not available in JVM tests). */
data class IntRect(val left: Int, val top: Int, val width: Int, val height: Int)

/** SCALER_CROP_REGION for digital zoom [ratio] on a [w]x[h] active array: centred, never wider than the array. */
fun centredCrop(w: Int, h: Int, ratio: Float): IntRect {
    val r = ratio.coerceAtLeast(1f)
    val cw = (w / r).toInt()
    val ch = (h / r).toInt()
    return IntRect((w - cw) / 2, (h - ch) / 2, cw, ch)
}

/**
 * Metering region (AE/AF) for a tap at ([x],[y]) in the stream frame: a box [fraction] of the visible
 * frame's width and height, centred on the point and kept inside the visible frame.
 *
 * [crop] is the camera's field of view in region coordinates (the crop region with SCALER_CROP_REGION
 * zoom; the whole active array with CONTROL_ZOOM_RATIO, whose region coordinates are post-zoom). The
 * stream shows the centred [streamW]:[streamH] part of it.
 */
fun meteringRect(x: Float, y: Float, crop: IntRect, streamW: Int, streamH: Int, fraction: Float = 0.1f): IntRect {
    val aspect = streamW.toDouble() / streamH
    val vw: Double
    val vh: Double
    if (crop.width.toDouble() / crop.height > aspect) {
        vh = crop.height.toDouble(); vw = vh * aspect
    } else {
        vw = crop.width.toDouble(); vh = vw / aspect
    }
    val vx = crop.left + (crop.width - vw) / 2
    val vy = crop.top + (crop.height - vh) / 2
    val w = (vw * fraction).toInt().coerceAtLeast(1)
    val h = (vh * fraction).toInt().coerceAtLeast(1)
    val px = vx + x.coerceIn(0f, 1f) * vw
    val py = vy + y.coerceIn(0f, 1f) * vh
    val left = (px - w / 2.0).coerceIn(vx, vx + vw - w)
    val top = (py - h / 2.0).coerceIn(vy, vy + vh - h)
    return IntRect(left.toInt(), top.toInt(), w, h)
}
