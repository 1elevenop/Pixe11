package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ToggleStateTest {
    @Test fun stoppedOffersGreenStart() {
        val ui = toggleUi(running = false, pending = Pending.None)
        assertEquals("Start", ui.label)
        assertEquals(TOGGLE_GREEN, ui.color)
        assertEquals(TOGGLE_ON_COLOR, ui.textColor)
        assertTrue(ui.enabled)
    }

    @Test fun runningOffersRedStop() {
        val ui = toggleUi(running = true, pending = Pending.None)
        assertEquals("Stop", ui.label)
        assertEquals(TOGGLE_RED, ui.color)
        assertEquals(TOGGLE_ON_COLOR, ui.textColor)
        assertTrue(ui.enabled)
    }

    @Test fun inFlightStartIsDisabledAndKeepsStartColour() {
        val ui = toggleUi(running = false, pending = Pending.Starting)
        assertEquals("Starting\u2026", ui.label)
        assertEquals(TOGGLE_GREEN, ui.color)
        assertFalse(ui.enabled)
    }

    @Test fun inFlightStopIsDisabledAndKeepsStopColour() {
        val ui = toggleUi(running = true, pending = Pending.Stopping)
        assertEquals("Stopping\u2026", ui.label)
        assertEquals(TOGGLE_RED, ui.color)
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
}
