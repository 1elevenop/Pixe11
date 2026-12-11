package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.json.JSONObject
import org.junit.Test

class FocusTest {
    @Test fun distanceInWords() {
        assertEquals("Auto", focusLabel(null))
        assertEquals("∞", focusLabel(0.0))
        assertEquals("10 cm", focusLabel(10.0))
        assertEquals("50 cm", focusLabel(2.0))
        assertEquals("1 m", focusLabel(1.0))
        assertEquals("1.5 m", focusLabel(1 / 1.5))
        assertEquals("20 m", focusLabel(0.05))
    }

    @Test fun sliderMapsLinearlyToDiopters() {
        assertEquals(0f, sliderToDiopters(0, 10.0))
        assertEquals(10f, sliderToDiopters(FOCUS_STEPS, 10.0))
        assertEquals(5f, sliderToDiopters(FOCUS_STEPS / 2, 10.0))
        assertEquals(10f, sliderToDiopters(FOCUS_STEPS + 50, 10.0))  // clamped
        assertEquals(FOCUS_STEPS / 2, dioptersToSlider(5.0, 10.0))
        assertEquals(FOCUS_STEPS, dioptersToSlider(99.0, 10.0))
        assertEquals(0, dioptersToSlider(3.0, 0.0))  // fixed focus
    }

    @Test fun statusCarriesTheFocusOnlyForALensWithManualFocus() {
        val b = BatteryInfo(50, false, 30.0)
        assertTrue(!statusJson(b, 30f, 4000).has("focus_diopters"))
        assertEquals(JSONObject.NULL, statusJson(b, 30f, 4000, focusSupported = true).get("focus_diopters"))
        assertEquals(2.5, statusJson(b, 30f, 4000, focusSupported = true, focusDiopters = 2.5).getDouble("focus_diopters"), 0.0)
    }
}
