package dev.phonecam.media

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EncoderSelectTest {
    @Test
    fun softwareNamesRecognised() {
        assertTrue(isSoftwareCodecName("OMX.google.h264.encoder"))
        assertTrue(isSoftwareCodecName("c2.android.avc.encoder"))
        assertFalse(isSoftwareCodecName("OMX.MTK.VIDEO.ENCODER.AVC"))
        assertFalse(isSoftwareCodecName("c2.mtk.avc.encoder"))
    }

    @Test
    fun hardwarePreferredWhenItSupportsTheConfig() {
        val c = listOf(
            EncoderCandidate("c2.android.avc.encoder", hardware = false, supports = true),
            EncoderCandidate("OMX.MTK.VIDEO.ENCODER.AVC", hardware = true, supports = true),
        )
        assertEquals("OMX.MTK.VIDEO.ENCODER.AVC", pickEncoder(c))
    }

    @Test
    fun softwareNeverUsedWhenHardwareExists() {
        // HW exists but rejects (e.g. 4K60): do not silently fall back to a slow SW encoder.
        val c = listOf(
            EncoderCandidate("OMX.MTK.VIDEO.ENCODER.AVC", hardware = true, supports = false),
            EncoderCandidate("c2.android.avc.encoder", hardware = false, supports = true),
        )
        assertNull(pickEncoder(c))
    }

    @Test
    fun softwareUsedOnlyWhenNoHardware() {
        val c = listOf(EncoderCandidate("c2.android.avc.encoder", hardware = false, supports = true))
        assertEquals("c2.android.avc.encoder", pickEncoder(c))
        assertNull(pickEncoder(emptyList()))
    }

    @Test
    fun codecConfigBuffersAccumulate() {
        val acc = CodecConfigAccumulator()
        val sps = byteArrayOf(0, 0, 0, 1, 0x67, 1)
        val pps = byteArrayOf(0, 0, 0, 1, 0x68, 2)
        assertArrayEquals(sps, acc.add(sps))
        assertArrayEquals(sps + pps, acc.add(pps))
        assertArrayEquals(sps + pps, acc.current)
    }
}
