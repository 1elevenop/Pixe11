package dev.phonecam.media

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ConfigFallbackTest {
    private val defaults = StreamConfig()
    private val good = StreamConfig(1280, 720, 30, 8000)
    private val bad = StreamConfig(3840, 2160, 30, 50000, "hevc")

    @Test
    fun noLastGoodFallsBackToDefaultsThenStops() {
        val f = ConfigFallback(defaults)
        assertEquals(defaults, f.failed(bad))
        assertNull(f.failed(defaults))
    }

    @Test
    fun revertsToLastGoodThenDefaultsThenStops() {
        val f = ConfigFallback(defaults)
        f.succeeded(good)
        assertEquals(good, f.failed(bad))
        assertEquals(defaults, f.failed(good))
        assertNull(f.failed(defaults))
    }

    @Test
    fun failingDefaultsWithNothingElseStopsImmediately() {
        assertNull(ConfigFallback(defaults).failed(defaults))
    }

    @Test
    fun lastGoodEqualToDefaultsIsTriedOnce() {
        val f = ConfigFallback(defaults)
        f.succeeded(defaults)
        assertEquals(defaults, f.failed(bad))
        assertNull(f.failed(defaults))
    }

    @Test
    fun aFailingLastGoodIsNotRetried() {
        val f = ConfigFallback(defaults)
        f.succeeded(good)
        assertEquals(defaults, f.failed(good))   // the running good config broke: try defaults
        assertNull(f.failed(defaults))
    }

    @Test
    fun successStartsAFreshEpisode() {
        val f = ConfigFallback(defaults)
        f.succeeded(good)
        assertEquals(good, f.failed(bad))
        f.succeeded(good)
        assertEquals(good, f.failed(bad))   // a later bad change may revert again
        assertEquals(defaults, f.failed(good))
    }

    @Test
    fun newEpisodeAllowsRetryAfterGivingUp() {
        val f = ConfigFallback(defaults)
        assertEquals(defaults, f.failed(bad))
        assertNull(f.failed(defaults))
        f.newEpisode()   // e.g. the PC reconnected
        assertEquals(defaults, f.failed(bad))
    }

    @Test
    fun successUpdatesLastGood() {
        val f = ConfigFallback(defaults)
        assertNull(f.lastGood)
        f.succeeded(good)
        assertEquals(good, f.lastGood)
    }
}
