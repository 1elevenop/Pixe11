package dev.phonecam

import dev.phonecam.net.PairingSession
import dev.phonecam.net.PairingSession.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PairScreenTest {
    private fun screen(state: State, scanned: String? = null, confirmed: Boolean = false, noScan: NoScan? = null) =
        pairScreen(state, scanned, confirmed, noScan)

    @Test
    fun onlyWaitingWithoutACodeScans() {
        assertTrue(screen(State.Waiting).scan)
        assertFalse(screen(State.Waiting, scanned = "Desk").scan)
        for (s in listOf(State.Closed, State.Digits("012345", "Desk"), State.Done("Desk"), State.Failed("wrong"))) assertFalse(screen(s).scan)
    }

    @Test
    fun everyReasonNotToScanOffersTheNumbers() {
        for (why in NoScan.entries) {
            val s = screen(State.Waiting, noScan = why)
            assertFalse(s.scan)
            assertTrue(s.text, "Compare numbers" in s.text)
            assertEquals(why == NoScan.Permission, s.allowCamera)
        }
    }

    @Test
    fun digitsAreConfirmedOnce() {
        val s = screen(State.Digits("012345", "Desk"))
        assertEquals("012345", s.digits)
        assertEquals("Desk", s.title)
        assertTrue(s.match)
        assertFalse(screen(State.Digits("012345", "Desk"), confirmed = true).match)
    }

    @Test
    fun aFailureSaysWhyAndCanBeTriedAgain() {
        val reasons = listOf(PairingSession.TIMEOUT, PairingSession.WRONG, PairingSession.CANCELLED, PairingSession.LOST,
            PairingSession.FULL, PairingSession.NOT_SAVED)
        assertEquals(reasons.size, reasons.map { screen(State.Failed(it)).text }.toSet().size)
        for (r in reasons + "something new") {
            val s = screen(State.Failed(r))
            assertTrue(s.again && s.text.isNotEmpty())
            assertNull(s.digits)
        }
    }

    @Test
    fun doneNamesThePc() {
        val s = screen(State.Done("Desk"))
        assertTrue(s.done && "Desk" in s.text)
    }
}
