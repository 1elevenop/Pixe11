package dev.phonecam

import android.os.BatteryManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StatusTest {
    @Test fun decodesBattery() {
        val b = batteryInfo(level = 57, scale = 100, status = BatteryManager.BATTERY_STATUS_CHARGING, tempTenthsC = 372)
        assertEquals(57, b.percent)
        assertTrue(b.charging)
        assertEquals(37.2, b.tempC, 1e-9)
    }

    @Test fun scaleIsHonouredAndFullCountsAsCharging() {
        val b = batteryInfo(level = 127, scale = 255, status = BatteryManager.BATTERY_STATUS_FULL, tempTenthsC = 300)
        assertEquals(49, b.percent)
        assertTrue(b.charging)
    }

    @Test fun unknownLevelAndDischarging() {
        val b = batteryInfo(level = -1, scale = -1, status = BatteryManager.BATTERY_STATUS_DISCHARGING, tempTenthsC = 250)
        assertEquals(-1, b.percent)
        assertFalse(b.charging)
    }

    @Test fun statusJsonHasExactKeys() {
        val j = statusJson(BatteryInfo(80, false, 36.5), 29.5f, 4200)
        assertEquals(80, j.getInt("battery"))
        assertFalse(j.getBoolean("charging"))
        assertEquals(36.5, j.getDouble("temp_c"), 1e-9)
        assertEquals(29.5, j.getDouble("fps"), 1e-6)
        assertEquals(4200, j.getInt("bitrate_kbps"))
        assertFalse(j.has("hot"))
        assertFalse(j.has("rotation"))   // not known yet: omitted (the PC treats that as 0)
    }

    @Test fun videoAndAudioOnlyWhenOff() {
        val on = statusJson(BatteryInfo(80, false, 30.0), 30f, 1)
        assertFalse(on.has("video"))
        assertFalse(on.has("audio"))
        val micOnly = statusJson(BatteryInfo(80, false, 30.0), 0f, 0, video = false)
        assertFalse(micOnly.getBoolean("video"))
        assertFalse(micOnly.has("audio"))
        val camOnly = statusJson(BatteryInfo(80, false, 30.0), 30f, 1, audio = false)
        assertFalse(camOnly.getBoolean("audio"))
        assertFalse(camOnly.has("video"))
    }

    @Test fun rotationWhenKnown() {
        assertEquals(90, statusJson(BatteryInfo(80, false, 30.0), 30f, 1, rotation = 90).getInt("rotation"))
        assertEquals(0, statusJson(BatteryInfo(80, false, 30.0), 30f, 1, rotation = 0).getInt("rotation"))
    }

    @Test fun hotFlagAtThreshold() {
        assertTrue(statusJson(BatteryInfo(80, false, 45.0), 30f, 1).getBoolean("hot"))
        assertFalse(statusJson(BatteryInfo(80, false, 44.9), 30f, 1).has("hot"))
    }
}
