package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UsageLogTest {
    private var t = 10_000L
    private val log = UsageLog(now = { t }, wallNow = { 1_700_000_000_000L })

    @Test
    fun sessionSpansCameraThenMicAndEndsWhenBothStop() {
        assertNull(log.update(camera = false, mic = false))
        log.update(camera = true, mic = false)
        assertTrue(log.running)
        t += 30_000
        log.update(camera = true, mic = true)
        t += 30_000
        log.update(camera = false, mic = true)
        assertEquals(60_000L, log.elapsedMs())
        t += 15_000
        val s = log.update(camera = false, mic = false)
        assertEquals(UsageSession(1_700_000_000_000L, 75_000L, camera = true, mic = true), s)
        assertEquals("Camera + mic", s!!.kind)
        assertEquals(listOf(s), log.history)
        assertFalse(log.running)
    }

    @Test
    fun shortBlipsAreNotLoggedAndNewestComesFirst() {
        log.update(camera = true, mic = false)
        t += 500
        assertNull(log.stop())
        assertNull(log.stop())
        log.update(camera = true, mic = false); t += 2000; log.stop()
        log.update(camera = false, mic = true); t += 2000; log.stop()
        assertEquals(listOf("Mic", "Camera"), log.history.map { it.kind })
    }

    @Test
    fun keepsTheLast100() {
        repeat(UsageLog.MAX + 5) { log.update(camera = true, mic = false); t += 2000; log.stop() }
        assertEquals(UsageLog.MAX, log.history.size)
    }

    @Test
    fun jsonRoundTripAndBadInput() {
        val h = listOf(UsageSession(1, 61_000, true, false), UsageSession(2, 5_000, false, true))
        assertEquals(h, UsageLog.fromJson(UsageLog.toJson(h)))
        assertEquals(emptyList<UsageSession>(), UsageLog.fromJson(null))
        assertEquals(emptyList<UsageSession>(), UsageLog.fromJson("not json"))
        assertEquals(1, UsageLog.fromJson("""[{"start":1},{"start":1,"ms":2,"camera":true,"mic":false}]""").size)
    }

    @Test
    fun formatsDurations() {
        assertEquals("0:07", formatDuration(7_900))
        assertEquals("12:34", formatDuration(754_000))
        assertEquals("1:02:03", formatDuration(3_723_000))
    }
}
