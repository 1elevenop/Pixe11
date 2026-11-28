package dev.phonecam.camera

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CameraSettingsTest {
    @Test
    fun kelvinGainsAreNeutralAtReferenceAndWarmLightBoostsBlue() {
        val ref = kelvinToGains(KELVIN_REFERENCE, null)
        ref.forEach { assertEquals(1f, it, 1e-4f) }
        val base = floatArrayOf(2f, 1f, 1f, 1.6f)
        kelvinToGains(KELVIN_REFERENCE, base).zip(base.toList()).forEach { (g, b) -> assertEquals(b, g, 1e-4f) }
        val warm = kelvinToGains(2700, null)   // incandescent light: cut red, boost blue
        assertTrue(warm[0] < 1f && warm[3] > 1f)
        assertEquals(1f, warm[1], 1e-6f)
        val cool = kelvinToGains(9000, null)
        assertTrue(cool[0] > 1f && cool[3] < 1f)
        kelvinToGains(2000, null).forEach { assertTrue(it in 0.25f..4f) }   // bounded at the extremes
    }

    @Test
    fun centredCropForZoom() {
        assertEquals(IntRect(0, 0, 4000, 3000), centredCrop(4000, 3000, 1f))
        assertEquals(IntRect(1000, 750, 2000, 1500), centredCrop(4000, 3000, 2f))
        assertEquals(IntRect(0, 0, 4000, 3000), centredCrop(4000, 3000, 0.5f))   // never wider than the array
    }

    @Test
    fun meteringRectFollowsTheVisible16by9Frame() {
        // 4:3 array, 16:9 stream: visible frame is 4000x2250 starting at y=375.
        val centre = meteringRect(0.5f, 0.5f, IntRect(0, 0, 4000, 3000), 1920, 1080)
        assertEquals(IntRect(1800, 1387, 400, 225), centre)
        val corner = meteringRect(0f, 0f, IntRect(0, 0, 4000, 3000), 1920, 1080)
        assertEquals(IntRect(0, 375, 400, 225), corner)   // clamped inside the visible frame
        val zoomed = meteringRect(1f, 1f, IntRect(1000, 750, 2000, 1500), 1920, 1080)
        assertEquals(IntRect(2800, 1950, 200, 112), zoomed)
    }

    @Test
    fun helloJsonHasEveryKeyTheUiReads() {
        val caps = CameraCaps(
            id = "0", facing = "back", sizes = listOf(SizeCap(1920, 1080, 60)), zoomMin = 1.0, zoomMax = 10.0,
            torch = true, ois = false, eis = true, evMin = -12, evMax = 12, evStep = 1.0 / 6, manualWb = true,
            isoRange = 100..6400, shutterNs = 10_000L..33_333_333L, focusMinDiopters = 10.0,
            codecSizes = mapOf("h264" to listOf(SizeCap(1920, 1080, 30)), "hevc" to listOf(SizeCap(1920, 1080, 60))),
        )
        val bare = CameraCaps(id = "2", facing = "front")
        val hello = helloJson(listOf(caps, bare), listOf("h264", "hevc"))
        val cam = hello.getJSONArray("cameras").getJSONObject(0)
        assertEquals(
            setOf("id", "facing", "sizes", "zoom", "torch", "ois", "eis", "iso", "shutter_ns",
                  "focus_min_diopters", "ev", "ev_step", "manual_wb", "codec_sizes"),
            cam.keys().asSequence().toSet(),
        )
        assertEquals("[[1920,1080,60]]", cam.getJSONArray("sizes").toString())
        val codecSizes = cam.getJSONObject("codec_sizes")
        assertEquals("[[1920,1080,30]]", codecSizes.getJSONArray("h264").toString())
        assertEquals("[[1920,1080,60]]", codecSizes.getJSONArray("hevc").toString())
        assertEquals(listOf(1.0, 10.0), cam.getJSONArray("zoom").doubles())
        assertEquals(listOf(100.0, 6400.0), cam.getJSONArray("iso").doubles())
        assertEquals(listOf(10_000.0, 33_333_333.0), cam.getJSONArray("shutter_ns").doubles())
        assertEquals(listOf(-12.0, 12.0), cam.getJSONArray("ev").doubles())
        assertEquals(0.1667, cam.getDouble("ev_step"), 1e-9)
        assertEquals(10.0, cam.getDouble("focus_min_diopters"), 0.0)
        assertTrue(cam.getBoolean("manual_wb"))
        assertEquals(JSONArray(listOf("h264", "hevc")).toString(), hello.getJSONArray("codecs").toString())

        // Missing capabilities are explicit nulls / false, never absent keys.
        val b = hello.getJSONArray("cameras").getJSONObject(1)
        for (k in listOf("iso", "shutter_ns", "focus_min_diopters")) assertTrue(k, b.isNull(k) && b.has(k))
        assertFalse(b.getBoolean("manual_wb"))
        assertFalse(b.getBoolean("torch"))
        assertEquals(listOf(1.0, 1.0), b.getJSONArray("zoom").doubles())
        assertEquals("[]", b.getJSONArray("sizes").toString())
        assertEquals("{}", b.getJSONObject("codec_sizes").toString())
        assertTrue(JSONObject(hello.toString()).has("cameras"))   // round-trips
    }

    private fun JSONArray.doubles() = (0 until length()).map { getDouble(it) }

    @Test
    fun stabilizationPrefersOisAndNeverUsesBoth() {
        val both = CameraCaps(id = "0", ois = true, eis = true)
        assertEquals(StabilizationModes(ois = true, eis = false), stabilizationFor(true, both))
        assertEquals(StabilizationModes(ois = false, eis = false), stabilizationFor(false, both))
        val eisOnly = CameraCaps(id = "0", eis = true)
        assertEquals(StabilizationModes(ois = null, eis = true), stabilizationFor(true, eisOnly))
        assertEquals(StabilizationModes(ois = null, eis = false), stabilizationFor(false, eisOnly))
        val oisOnly = CameraCaps(id = "0", ois = true)
        assertEquals(StabilizationModes(ois = true, eis = null), stabilizationFor(true, oisOnly))
        assertEquals(StabilizationModes(null, null), stabilizationFor(true, CameraCaps(id = "0")))
    }

    @Test
    fun helloListsTheDefaultCameraFirst() {
        val cams = listOf(CameraCaps("1", "front"), CameraCaps("2", "external"), CameraCaps("0", "back"), CameraCaps("3", "back"))
        assertEquals(listOf("0", "1", "2", "3"), withDefaultFirst(cams).map { it.id })
        assertEquals(listOf("1", "2"), withDefaultFirst(cams.take(2)).map { it.id })   // no back camera: keep order
        assertEquals(emptyList<CameraCaps>(), withDefaultFirst(emptyList()))
        val hello = helloJson(withDefaultFirst(cams), listOf("h264"))
        assertEquals("0", hello.getJSONArray("cameras").getJSONObject(0).getString("id"))
    }
}
