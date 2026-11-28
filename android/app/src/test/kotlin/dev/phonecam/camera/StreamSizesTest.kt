package dev.phonecam.camera

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StreamSizesTest {
    private val ae = listOf(15..15, 15..30, 30..30, 60..60, 15..60)
    private val any: (Int) -> Boolean = { true }

    @Test
    fun maxFpsPicksHighestReachable() {
        assertEquals(60, maxStreamFps(ae, 16_666_666L, any))
        assertEquals(30, maxStreamFps(listOf(15..30, 30..30), 16_666_666L, any))
    }

    @Test
    fun maxFpsLimitedByMinFrameDuration() {
        assertEquals(30, maxStreamFps(ae, 33_333_333L, any))   // sensor can only do 30 at this size
        assertNull(maxStreamFps(ae, 50_000_000L, any))          // 20 fps max
        assertEquals(60, maxStreamFps(ae, 0L, any))             // 0 = unknown, no limit
    }

    @Test
    fun maxFpsLimitedByEncoder() {
        assertEquals(30, maxStreamFps(ae, 16_666_666L) { it <= 30 })
        assertNull(maxStreamFps(ae, 16_666_666L) { false })
    }

    @Test
    fun maxFpsNeedsAeRangeContainingFps() {
        assertNull(maxStreamFps(listOf(10..24), 0L, any))
        assertEquals(30, maxStreamFps(listOf(24..30), 0L, any))
    }

    @Test
    fun sizeCapsKeepOnlyStandardSizesBothSidesSupport() {
        val camera = listOf(Size2(4000, 3000), Size2(3840, 2160), Size2(1920, 1080), Size2(1280, 720), Size2(640, 480))
        val caps = streamSizeCaps(
            camera,
            ae,
            minFrameDurationNs = { if (it.width >= 3840) 33_333_333L else 16_666_666L },
            encoderSupports = { s, fps -> !(s.width >= 3840 && fps > 30) },
        )
        assertEquals(listOf(SizeCap(1280, 720, 60), SizeCap(1920, 1080, 60), SizeCap(3840, 2160, 30)), caps)
    }

    @Test
    fun sizeCapsDropsSizesCameraLacksOrEncoderRejects() {
        val caps = streamSizeCaps(
            listOf(Size2(1920, 1080), Size2(1280, 720)),
            listOf(30..30),
            minFrameDurationNs = { 33_333_333L },
            encoderSupports = { s, _ -> s.width != 1280 },
        )
        assertEquals(listOf(SizeCap(1920, 1080, 30)), caps)
    }

    @Test
    fun mergedSizeCapsAreTheUnionWithTheBestFpsInStandardOrder() {
        val h264 = listOf(SizeCap(1280, 720, 30), SizeCap(1920, 1080, 30))
        val hevc = listOf(SizeCap(1920, 1080, 60), SizeCap(3840, 2160, 30), SizeCap(1280, 720, 30))
        assertEquals(
            listOf(SizeCap(1280, 720, 30), SizeCap(1920, 1080, 60), SizeCap(3840, 2160, 30)),
            mergeSizeCaps(listOf(h264, hevc)),
        )
        assertEquals(emptyList<SizeCap>(), mergeSizeCaps(emptyList()))
        assertEquals(h264, mergeSizeCaps(listOf(h264)))
    }

    @Test
    fun aeRangePrefersExactFixedRange() {
        assertEquals(30..30, chooseAeRange(ae, 30))
        assertEquals(60..60, chooseAeRange(ae, 60))
    }

    @Test
    fun aeRangeFallsBackToHighestLowerBound() {
        assertEquals(24..30, chooseAeRange(listOf(7..30, 24..30, 15..60), 30))
        assertEquals(15..60, chooseAeRange(listOf(7..30, 15..60), 60))
        assertNull(chooseAeRange(listOf(7..30), 60))
    }

    @Test
    fun previewSizeIsLargestMatchingAspectWithinLimit() {
        val sizes = listOf(Size2(4000, 3000), Size2(2560, 1440), Size2(1920, 1080), Size2(1440, 1080), Size2(1280, 720))
        assertEquals(Size2(1920, 1080), choosePreviewSize(sizes, 1920, 1080))
        assertEquals(Size2(1920, 1080), choosePreviewSize(sizes, 3840, 2160))
        assertEquals(Size2(1440, 1080), choosePreviewSize(sizes, 4, 3))
    }

    @Test
    fun previewSizeFallsBackToLargestWithinLimit() {
        // 1600x1200 is taller than 1080, so the largest 4:3 that fits is 1440x1080.
        val sizes = listOf(Size2(4000, 3000), Size2(1600, 1200), Size2(1440, 1080), Size2(800, 600))
        assertEquals(Size2(1440, 1080), choosePreviewSize(sizes, 1920, 1080))
        assertNull(choosePreviewSize(emptyList(), 1920, 1080))
    }
}
