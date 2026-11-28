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

    @Test fun muteArrivingBetweenNewSessionAndAttachWins() {
        val m = MicState()
        m.newSession()          // reader thread, synchronously in onClientAuthed
        m.set(false)            // the PC's mute, right behind it on the same thread
        val got = mutableListOf<Boolean>()
        m.attach { got += it }  // control thread, later
        assertEquals(listOf(false), got)
    }

    @Test fun setRacingAttachIsAppliedAfterIt() {
        val m = MicState()
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val done = java.util.Collections.synchronizedList(mutableListOf<Boolean>())   // in completion order
        val first = java.util.concurrent.atomic.AtomicBoolean(true)
        val a = Thread { m.attach { v -> if (first.getAndSet(false)) { entered.countDown(); release.await() }; done += v } }
        a.start()
        entered.await()
        val b = Thread { m.set(false) }
        b.start()
        b.join(200)             // must be blocked behind attach, not overtaking it
        release.countDown()
        a.join(); b.join()
        assertEquals(listOf(true, false), done.toList())
        assertEquals(false, m.on)
    }
}
