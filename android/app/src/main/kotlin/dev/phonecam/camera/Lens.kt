package dev.phonecam.camera

import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager

/**
 * A camera id as the protocol uses it: a public camera ("0"), or one hidden lens of a logical
 * multi-camera ("0:7" = camera "0", physical lens "7"). Some phones (Samsung) give third-party apps
 * no other way to a lens: zooming the logical camera never switches to it. A hidden lens is
 * streamed by opening the logical camera and asking for the physical lens on every output.
 */
data class LensId(val logical: String, val physical: String?) {
    companion object {
        fun parse(id: String): LensId {
            val i = id.indexOf(':')
            return if (i <= 0 || i == id.length - 1) LensId(id, null) else LensId(id.substring(0, i), id.substring(i + 1))
        }
    }
}

/** The characteristics that describe what [id] streams (the hidden lens's own, for "0:7"). */
fun lensCharacteristics(manager: CameraManager, id: String): CameraCharacteristics {
    val lens = LensId.parse(id)
    return manager.getCameraCharacteristics(lens.physical ?: lens.logical)
}


/** 35 mm-equivalent focal length of a lens [focalMm] on a sensor of [sensorMm] (width, height), or null. */
fun focalEq35(focalMm: Float?, sensorMm: Pair<Float, Float>?): Double? {
    if (focalMm == null || focalMm <= 0f || sensorMm == null) return null
    val diag = kotlin.math.hypot(sensorMm.first.toDouble(), sensorMm.second.toDouble())
    return if (diag > 0) focalMm * 43.27 / diag else null
}

/** How much closer than [reference] a lens of [focalEq] mm looks, e.g. 5.05 for a periscope. */
fun relativeZoom(focalEq: Double?, reference: Double?): Double? =
    if (focalEq == null || reference == null || reference <= 0) null else focalEq / reference

/** "0.6×" below 1.5 (one decimal), "3×" from 1.5 (whole numbers, as phone makers label them). */
fun zoomLabel(z: Double): String =
    if (z < 1.5) "%.1f×".format(java.util.Locale.ROOT, z) else "${kotlin.math.round(z).toInt()}×"

/**
 * Names every camera for the PC and drops hidden lenses that add nothing. [public] has the default
 * camera first. Back lenses are named by how much closer they look than the default back camera
 * ("Ultrawide 0.6×", "Back", "Tele 3×", "Tele 5×"); front ones relative to the first front camera.
 * A hidden lens within 12 % of the reference or of a public camera of the same facing (e.g. the main
 * lens inside a logical camera) is left out.
 */
fun labelLenses(public: List<CameraCaps>, hidden: List<CameraCaps>): List<CameraCaps> {
    val refs = mapOf(
        "back" to public.firstOrNull { it.facing == "back" }?.focalEq35,
        "front" to public.firstOrNull { it.facing == "front" }?.focalEq35,
    )
    fun near(a: Double?, b: Double?) = a != null && b != null && kotlin.math.abs(a / b - 1) < 0.12
    val kept = hidden.filter { lens ->
        val ref = refs[lens.facing]
        lens.focalEq35 != null && !near(lens.focalEq35, ref) &&
            public.none { it.facing == lens.facing && near(it.focalEq35, lens.focalEq35) }
    }
    val firstOfFacing = mutableSetOf<String>()
    return (public + kept).map { c ->
        val first = firstOfFacing.add(c.facing)
        val z = relativeZoom(c.focalEq35, refs[c.facing])
        val base = when (c.facing) { "front" -> "Front"; "external" -> "External"; else -> "Back" }
        val label = when {
            z == null || first || kotlin.math.abs(z - 1) < 0.12 -> if (first) base else "$base ${c.id}"
            z < 1 -> (if (c.facing == "back") "Ultrawide " else "$base ") + zoomLabel(z)
            else -> (if (c.facing == "back") "Tele " else "$base ") + zoomLabel(z)
        }
        c.copy(label = label)
    }
}
