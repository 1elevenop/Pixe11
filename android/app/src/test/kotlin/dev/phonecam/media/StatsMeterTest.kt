package dev.phonecam.media

import org.junit.Assert.assertEquals
import org.junit.Test

class StatsMeterTest {
    private val s = 1_000_000_000L

    @Test fun emptyIsZero() {
        val (fps, kbps) = StatsMeter().snapshot(5 * s)
        assertEquals(0f, fps, 0f)
        assertEquals(0, kbps)
    }

    @Test fun thirtyFramesOfOneKilobyteInOneSecond() {
        val m = StatsMeter()
        for (i in 0 until 30) m.onFrame(1000, 10 * s + i * s / 30)
        val (fps, kbps) = m.snapshot(10 * s + s - 1)
        assertEquals(30f, fps, 0f)
        assertEquals(240, kbps)   // 30 * 1000 B * 8 / 1000
    }

    @Test fun framesOlderThanOneSecondDropOut() {
        val m = StatsMeter()
        m.onFrame(5000, 1 * s)
        m.onFrame(1000, 2 * s + 500_000_000)
        val (fps, kbps) = m.snapshot(3 * s)   // the first is 2 s old, the second 0.5 s old
        assertEquals(1f, fps, 0f)
        assertEquals(8, kbps)
    }

    @Test fun windowEdgeIsExclusiveOldInclusiveNew() {
        val a = StatsMeter().apply { onFrame(1000, 1 * s) }
        val b = StatsMeter().apply { onFrame(1000, 1 * s) }
        assertEquals(0f, a.snapshot(2 * s).first, 0f)        // exactly 1 s old: out
        assertEquals(1f, b.snapshot(2 * s - 1).first, 0f)    // 1 ns younger: in
    }

    @Test fun idleStreamDecaysToZero() {
        val m = StatsMeter()
        m.onFrame(1000, 1 * s)
        m.snapshot(1 * s + 1)
        val (fps, kbps) = m.snapshot(60 * s)
        assertEquals(0f, fps, 0f)
        assertEquals(0, kbps)
    }

    @Test fun reportsWithinFrameRateAtSteadyState() {
        val m = StatsMeter()
        var t = 0L
        var last = 0L
        repeat(100) { last = t; m.onFrame(2000, t); t += s / 25 }
        val (fps, _) = m.snapshot(last)
        assertEquals(25f, fps, 0f)
    }
}
