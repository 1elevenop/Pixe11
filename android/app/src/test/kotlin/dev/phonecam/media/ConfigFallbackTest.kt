package dev.phonecam.media

import dev.phonecam.camera.SizeCap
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

    private val sizes1080 = listOf(SizeCap(1280, 720, 30), SizeCap(1920, 1080, 30))
    private val sizes720 = listOf(SizeCap(1280, 720, 30))

    @Test
    fun defaultChainEndsWithSafe720p() {
        val f = ConfigFallback()
        assertEquals(defaults, f.failed(bad))
        assertEquals(ConfigFallback.SAFE, f.failed(defaults))
        assertNull(f.failed(ConfigFallback.SAFE))
    }

    @Test
    fun chainForA1080pCameraIs1080pThenSafe() {
        assertEquals(listOf(defaults, ConfigFallback.SAFE), ConfigFallback.chainFor(sizes1080, listOf("h264")))
    }

    @Test
    fun chainForAWeakEncoderWithout1080pStartsAt720p() {
        val chain = ConfigFallback.chainFor(sizes720, listOf("h264"))
        assertEquals(StreamConfig(1280, 720, 30, 16000), chain[0])
        assertEquals(ConfigFallback.SAFE, chain[1])
        val f = ConfigFallback { chain }
        assertEquals(chain[0], f.failed(defaults))   // the unstartable 1080p default reverts to 720p
        assertEquals(ConfigFallback.SAFE, f.failed(chain[0]))
        assertNull(f.failed(ConfigFallback.SAFE))
    }

    @Test
    fun chainWithNoSizesIsJustSafe() {
        assertEquals(listOf(ConfigFallback.SAFE), ConfigFallback.chainFor(emptyList(), listOf("h264")))
    }

    @Test
    fun safeIsAValidH264OnlyConfig() {
        assertNull(ConfigFallback.SAFE.validate(sizes720, listOf("h264")))
    }
}
