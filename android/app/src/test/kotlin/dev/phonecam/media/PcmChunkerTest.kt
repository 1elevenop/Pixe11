package dev.phonecam.media

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PcmChunkerTest {
    private class Out { val pts = mutableListOf<Long>(); val data = mutableListOf<ByteArray>() }

    private fun chunker(out: Out, start: Long = 1_000_000L) =
        PcmChunker(start) { p, d -> out.pts += p; out.data += d }

    private fun bytes(n: Int, v: Int = 1) = ByteArray(n) { v.toByte() }

    @Test fun exactChunkEmitsOnce() {
        val o = Out(); chunker(o).add(bytes(960), 960)
        assertEquals(1, o.data.size)
        assertEquals(960, o.data[0].size)
        assertEquals(1_000_000L, o.pts[0])
    }

    @Test fun smallReadsAccumulate() {
        val o = Out(); val c = chunker(o)
        repeat(9) { c.add(bytes(100), 100) }   // 900 bytes
        assertEquals(0, o.data.size)
        c.add(bytes(100), 100)                  // 1000 -> one chunk, 40 left over
        assertEquals(1, o.data.size)
        c.add(bytes(920), 920)                  // 960 -> second chunk
        assertEquals(2, o.data.size)
    }

    @Test fun largeReadSplitsAndPtsAdvances() {
        val o = Out(); chunker(o).add(bytes(960 * 3 + 10), 960 * 3 + 10)
        assertEquals(listOf(1_000_000L, 1_010_000L, 1_020_000L), o.pts)
        assertTrue(o.data.all { it.size == 960 })
    }

    @Test fun contentPreservedAcrossBoundaries() {
        val o = Out(); val c = chunker(o)
        val src = ByteArray(1920) { (it % 251).toByte() }
        c.add(src, 700); c.add(src.copyOfRange(700, 1920), 1220)
        assertArrayEquals(src.copyOfRange(0, 960), o.data[0])
        assertArrayEquals(src.copyOfRange(960, 1920), o.data[1])
    }

    @Test fun addHonoursLengthNotBufferSize() {
        val o = Out(); val c = chunker(o)
        c.add(bytes(2000), 500)
        assertEquals(0, o.data.size)
        c.add(bytes(2000), 460)
        assertEquals(1, o.data.size)
    }

    @Test fun mutedChunkIsZerosWithSameCadence() {
        val o = Out(); val c = chunker(o)
        c.add(bytes(960, 7), 960)
        c.enabled = false
        c.add(bytes(960, 7), 960)
        c.enabled = true
        c.add(bytes(960, 7), 960)
        assertEquals(listOf(1_000_000L, 1_010_000L, 1_020_000L), o.pts)
        assertTrue(o.data[0].all { it == 7.toByte() })
        assertArrayEquals(ByteArray(960), o.data[1])
        assertTrue(o.data[2].all { it == 7.toByte() })
    }

    @Test fun emittedChunksAreIndependentCopies() {
        val o = Out(); val c = chunker(o)
        val b = bytes(960, 5); c.add(b, 960); b.fill(9)
        assertTrue(o.data[0].all { it == 5.toByte() })
    }
}
