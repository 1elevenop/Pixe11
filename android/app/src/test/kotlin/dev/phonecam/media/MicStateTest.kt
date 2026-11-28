package dev.phonecam.media

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MicStateTest {
    @Test fun defaultsOn() = assertTrue(MicState().on)

    @Test fun setBeforeCaptureExistsIsAppliedOnAttach() {
        val m = MicState()
        m.set(false)                       // mic off arrives before startAudio created the capture
        val got = mutableListOf<Boolean>()
        m.attach { got += it }
        assertEquals(listOf(false), got)
    }

    @Test fun setWhileAttachedForwards() {
        val m = MicState(); val got = mutableListOf<Boolean>()
        m.attach { got += it }
        m.set(false); m.set(true)
        assertEquals(listOf(true, false, true), got)
    }

    @Test fun newSessionResetsToOnAndSurvivesReattach() {
        val m = MicState()
        m.set(false)
        m.newSession()
        assertTrue(m.on)
        val got = mutableListOf<Boolean>()
        m.attach { got += it }             // replacing client: existing capture re-attached
        assertEquals(listOf(true), got)
    }

    @Test fun detachStopsForwardingButKeepsValue() {
        val m = MicState(); val got = mutableListOf<Boolean>()
        m.attach { got += it }
        m.detach()
        m.set(false)
        assertEquals(listOf(true), got)
        assertEquals(false, m.on)
    }
}
