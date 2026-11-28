package dev.phonecam.media

import dev.phonecam.camera.SizeCap
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class StreamConfigTest {
    private val caps = listOf(SizeCap(1280, 720, 60), SizeCap(1920, 1080, 30), SizeCap(3840, 2160, 30))
    private val codecs = listOf("h264", "hevc")

    @Test
    fun defaultsMatchSharedContext() {
        val c = StreamConfig()
        assertEquals(1920, c.width)
        assertEquals(1080, c.height)
        assertEquals(30, c.fps)
        assertEquals(16000, c.bitrateKbps)
        assertEquals("h264", c.codec)
        assertEquals("video/avc", c.mime)
        assertEquals("video/hevc", c.copy(codec = "hevc").mime)
    }

    @Test
    fun toJsonUsesWireKeys() {
        val j = StreamConfig().toJson()
        assertEquals(setOf("codec", "width", "height", "fps", "bitrate_kbps"), j.keys().asSequence().toSet())
        assertEquals("h264", j.getString("codec"))
        assertEquals(1920, j.getInt("width"))
        assertEquals(1080, j.getInt("height"))
        assertEquals(30, j.getInt("fps"))
        assertEquals(16000, j.getInt("bitrate_kbps"))
    }

    @Test
    fun toJsonNamesTheStreamingCameraWhenGiven() {
        val j = StreamConfig().toJson("1")
        assertEquals(setOf("codec", "width", "height", "fps", "bitrate_kbps", "camera"), j.keys().asSequence().toSet())
        assertEquals("1", j.getString("camera"))
    }

    @Test
    fun mergeTakesOnlyGivenFields() {
        val base = StreamConfig()
        val m = base.merge(JSONObject("""{"cmd":"stream","width":1280,"height":720,"bitrate_kbps":8000}"""))
        assertEquals(StreamConfig(1280, 720, 30, 8000, "h264"), m)
        assertEquals(base, base.merge(JSONObject("""{"cmd":"stream"}""")))
        assertEquals("hevc", base.merge(JSONObject("""{"codec":"hevc","fps":60}""")).codec)
        assertEquals(60, base.merge(JSONObject("""{"codec":"hevc","fps":60}""")).fps)
    }

    @Test
    fun mergeKeepsCurrentValueForNonNumbers() {
        val m = StreamConfig().merge(JSONObject("""{"width":"wide","fps":null}"""))
        assertEquals(StreamConfig(), m)
    }

    @Test
    fun validAcceptsSupportedConfigs() {
        assertNull(StreamConfig().validate(caps, codecs))
        assertNull(StreamConfig(1280, 720, 60, 4000, "hevc").validate(caps, codecs))
        assertNull(StreamConfig(3840, 2160, 30, 50000).validate(caps, codecs))
    }

    @Test
    fun validateRejectsOutOfRange() {
        assertNotNull(StreamConfig(fps = 60).validate(caps, codecs))          // 1080p only 30
        assertNotNull(StreamConfig(fps = 24).validate(caps, codecs))
        assertNotNull(StreamConfig(640, 480).validate(caps, codecs))
        assertNotNull(StreamConfig(bitrateKbps = 3999).validate(caps, codecs))
        assertNotNull(StreamConfig(bitrateKbps = 50001).validate(caps, codecs))
        assertNotNull(StreamConfig(codec = "vp9").validate(caps, codecs))
        assertNotNull(StreamConfig(codec = "hevc").validate(caps, listOf("h264")))
    }

    @Test
    fun fitToAdaptsForAnotherCamera() {
        val front = listOf(SizeCap(1280, 720, 30), SizeCap(1920, 1080, 30))
        val c = StreamConfig(1920, 1080, 30, 8000, "hevc")
        assertEquals(c, c.fitTo(front, codecs))                                         // fits as is
        assertEquals(StreamConfig(1280, 720, 30, 8000), StreamConfig(1280, 720, 60, 8000).fitTo(front, codecs))
        assertEquals(StreamConfig(1920, 1080, 30, 20000), StreamConfig(3840, 2160, 30, 20000).fitTo(front, codecs))
        assertEquals(StreamConfig(1280, 720, 30), StreamConfig(3840, 2160, 60).fitTo(listOf(SizeCap(1280, 720, 30)), codecs))
        assertNull(StreamConfig().fitTo(emptyList(), codecs))
    }
}
