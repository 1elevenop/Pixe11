package dev.phonecam.media

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StallWatchTest {
    @Test
    fun noFrameYetCountsFromStart() {
        val w = StallWatch(startedMs = 1000, limitMs = 4000)
        assertFalse(w.stalled(5000))
        assertTrue(w.stalled(5001))
    }

    @Test
    fun framesKeepItAlive() {
        val w = StallWatch(startedMs = 0, limitMs = 4000)
        w.frame(3000)
        assertFalse(w.stalled(7000))
        w.frame(7000)
        assertFalse(w.stalled(10_000))
        assertTrue(w.stalled(11_001))
    }

    @Test
    fun oneKeyframeThenSilenceIsAStall() {
        // The Redmi HEVC case: one access unit right after start, then nothing.
        val w = StallWatch(startedMs = 0)
        w.frame(400)
        assertFalse(w.stalled(400 + StallWatch.LIMIT_MS))
        assertTrue(w.stalled(401 + StallWatch.LIMIT_MS))
    }
}
