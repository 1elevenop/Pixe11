package dev.phonecam

import android.content.Context
import kotlin.math.roundToInt

/** Steps of the phone's Focus slider: 0 = infinity, [FOCUS_STEPS] = the lens's closest focus. */
const val FOCUS_STEPS = 100

/** The focus distance in words: "Auto", "∞", "35 cm", "1.5 m" (1 / diopters metres). */
fun focusLabel(diopters: Double?): String = when {
    diopters == null -> "Auto"
    diopters <= 0.01 -> "∞"   // 100 m and beyond
    diopters > 1.0 -> "${(100 / diopters).roundToInt()} cm"
    else -> {
        val m = (10 / diopters).roundToInt() / 10.0
        if (m % 1.0 == 0.0) "${m.toInt()} m" else "$m m"
    }
}

/** Slider position (0..[FOCUS_STEPS]) -> diopters, linear up to [max] (the lens's minimum focus distance). */
fun sliderToDiopters(pos: Int, max: Double): Float =
    (max * pos.coerceIn(0, FOCUS_STEPS) / FOCUS_STEPS).toFloat()

fun dioptersToSlider(diopters: Double, max: Double): Int =
    if (max <= 0) 0 else (diopters / max * FOCUS_STEPS).roundToInt().coerceIn(0, FOCUS_STEPS)

/** Each lens remembers its manual focus (absent = autofocus), so switching back to it restores it. */
fun loadFocus(ctx: Context, lensId: String): Float? =
    prefs(ctx).let { p -> if (p.contains(focusKey(lensId))) p.getFloat(focusKey(lensId), 0f) else null }

fun saveFocus(ctx: Context, lensId: String, diopters: Float?) {
    val e = prefs(ctx).edit()
    if (diopters == null) e.remove(focusKey(lensId)) else e.putFloat(focusKey(lensId), diopters)
    e.apply()
}

private fun focusKey(lensId: String) = "focus_$lensId"
