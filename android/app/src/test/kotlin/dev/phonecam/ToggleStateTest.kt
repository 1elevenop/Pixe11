package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ToggleStateTest {
    @Test fun stoppedOffersStart() {
        val ui = toggleUi(running = false, pending = Pending.None)
        assertEquals("Start", ui.label)
        assertEquals(ToggleLook.Start, ui.look)
        assertTrue(ui.enabled)
    }

    @Test fun runningOffersStop() {
        val ui = toggleUi(running = true, pending = Pending.None)
        assertEquals("Stop", ui.label)
        assertEquals(ToggleLook.Stop, ui.look)
        assertTrue(ui.enabled)
    }

    @Test fun inFlightStartIsDisabledAndKeepsStartColour() {
        val ui = toggleUi(running = false, pending = Pending.Starting)
        assertEquals("Starting\u2026", ui.label)
        assertEquals(ToggleLook.Start, ui.look)
        assertFalse(ui.enabled)
    }

    @Test fun inFlightStopIsDisabledAndKeepsStopColour() {
        val ui = toggleUi(running = true, pending = Pending.Stopping)
        assertEquals("Stopping\u2026", ui.label)
        assertEquals(ToggleLook.Stop, ui.look)
        assertFalse(ui.enabled)
    }

    @Test fun pendingEndsWhenServiceReachesTheTarget() {
        assertEquals(Pending.None, settle(Pending.Starting, running = true))
        assertEquals(Pending.None, settle(Pending.Stopping, running = false))
    }

    @Test fun pendingStaysUntilTargetReached() {
        assertEquals(Pending.Starting, settle(Pending.Starting, running = false))
        assertEquals(Pending.Stopping, settle(Pending.Stopping, running = true))
        assertEquals(Pending.None, settle(Pending.None, running = true))
    }

    @Test fun realStateWinsOverStalePending() {
        // Stopped from the notification while a Start was pending is still shown as the real state once settled.
        val ui = toggleUi(running = true, pending = settle(Pending.Starting, running = true))
        assertEquals("Stop", ui.label)
    }

    @Test fun statusToneFollowsTheService() {
        assertEquals(StatusTone.Idle, statusTone(running = false, pcConnected = false, error = false))
        assertEquals(StatusTone.Waiting, statusTone(running = true, pcConnected = false, error = false))
        assertEquals(StatusTone.Live, statusTone(running = true, pcConnected = true, error = false))
        assertEquals(StatusTone.Error, statusTone(running = true, pcConnected = true, error = true))
        assertEquals(StatusTone.Idle, statusTone(running = false, pcConnected = false, error = true))
    }
}
