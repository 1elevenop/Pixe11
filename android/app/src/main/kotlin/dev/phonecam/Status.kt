package dev.phonecam

import android.content.Intent
import android.os.BatteryManager
import org.json.JSONObject

const val HOT_C = 45.0

/** Battery state decoded from the sticky ACTION_BATTERY_CHANGED intent. */
data class BatteryInfo(val percent: Int, val charging: Boolean, val tempC: Double)

fun batteryInfo(i: Intent?): BatteryInfo {
    if (i == null) return BatteryInfo(-1, false, 0.0)
    return batteryInfo(
        level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1),
        scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, -1),
        status = i.getIntExtra(BatteryManager.EXTRA_STATUS, -1),
        tempTenthsC = i.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0),
    )
}

fun batteryInfo(level: Int, scale: Int, status: Int, tempTenthsC: Int): BatteryInfo {
    val pct = if (level >= 0 && scale > 0) (level * 100f / scale).toInt().coerceIn(0, 100) else -1
    val charging = status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL
    return BatteryInfo(pct, charging, tempTenthsC / 10.0)
}

/**
 * STATUS payload; `hot` appears only when the battery is at or above [HOT_C], `rotation` (see
 * [streamRotation]) once the phone's orientation is known. `video` / `audio` appear (as false) only
 * while the phone sends no video / no mic audio (card 02, or no mic permission). `focus_diopters`
 * appears for a lens with manual focus: the manual distance, or null for autofocus. The PC ignores
 * unknown keys.
 */
fun statusJson(
    b: BatteryInfo, fps: Float, kbps: Int, rotation: Int? = null,
    video: Boolean = true, audio: Boolean = true,
    focusSupported: Boolean = false, focusDiopters: Double? = null,
): JSONObject = JSONObject()
    .put("battery", b.percent)
    .put("charging", b.charging)
    .put("temp_c", b.tempC)
    .put("fps", fps.toDouble())
    .put("bitrate_kbps", kbps)
    .also { if (b.tempC >= HOT_C) it.put("hot", true) }
    .also { if (rotation != null) it.put("rotation", rotation) }
    .also { if (!video) it.put("video", false) }
    .also { if (!audio) it.put("audio", false) }
    .also { if (focusSupported) it.put("focus_diopters", focusDiopters ?: JSONObject.NULL) }
