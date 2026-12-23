package dev.phonecam.net

import dev.phonecam.net.PairingSession.State
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class PairingSessionTest {
    private val f = ByteArray(32) { (it * 3).toByte() }
    private val secret = ByteArray(16) { (it + 40).toByte() }
    private val other = ByteArray(16) { (it + 90).toByte() }
    private val storage = TestPcStorage()
    private val pcs = PairedPcs(storage)
    @Volatile private var now = 5_000L
    private val logs = Collections.synchronizedList(mutableListOf<String>())
    private val states = Collections.synchronizedList(mutableListOf<State>())
    private val session = PairingSession(pcs, { "Phone" }, { now }, { logs.add(it) }).also { it.onState = { s -> states.add(s) } }

    @After fun tearDown() = session.close()

    private fun step(name: String) = JSONObject().put("step", name)
    private fun bytes(json: JSONObject) = json.toString().toByteArray()

    /** A PC in the conversation, without a network. */
    private inner class Pc(val how: String, val name: String = "Desk") {
        val np = ByteArray(32) { (it + 7).toByte() }
        lateinit var nh: ByteArray
        lateinit var attempt: PairingSession.Attempt
        var token: ByteArray? = null

        fun start(): PairingSession.Start = session.start(
            bytes(step("start").put("how", how).put("name", name).also { if (how == "qr") it.put("np", np.toHex()) }), f,
        ).also { if (it is PairingSession.Attempt) attempt = it }

        fun said(step: String): JSONObject {
            val json = (attempt.next() as PairingSession.Say).json
            assertEquals(step, json.getString("step"))
            return json
        }

        fun assertFailed(reason: String) {
            val last = attempt.next() as PairingSession.SayFail
            assertEquals("""{"reason":"$reason","step":"fail"}""", JSONObject(last.json.toString()).let {
                """{"reason":"${it.getString("reason")}","step":"${it.getString("step")}"}"""
            })
            assertNull(attempt.next())
            assertTrue(attempt.failed)
        }

        fun send(json: JSONObject) = attempt.receive(bytes(json))
        fun sendProof(s: ByteArray = secret) =
            send(step("proof").put("mac", PairingProof.proof(s, "pc", f, np, nh).toHex()))

        /** Up to where the proof or the user's look at the digits is next. */
        fun begin(): Pc {
            assertTrue(start() is PairingSession.Attempt)
            if (how == "digits") {
                val commit = said("commit").getString("commit")
                send(step("nonce").put("np", np.toHex()))
                readNonce()
                assertEquals(PairingProof.commit(nh).toHex(), commit)
            } else readNonce()
            return this
        }

        private fun readNonce() {
            val json = said("nonce")
            nh = hexBytes(json.getString("nh"), 32)!!
            assertEquals("Phone", json.getString("name"))
        }

        val digits get() = PairingProof.digits(f, np, nh)

        fun finish(send: (JSONObject) -> Unit = { token = hexBytes(it.getString("token"), 32) }): PairedPc? {
            assertEquals(PairingSession.Finish, attempt.next())
            return attempt.finish(send)
        }

        /** Connects again with the token, as the server reports it. */
        fun comesBack() = session.connected(pcs.find(token!!)!!.id)
    }

    private fun refused(start: PairingSession.Start) = (start as PairingSession.Refused).reason

    @Test(timeout = 10000) fun digitsEndWithATokenThatFindAccepts() {
        session.open()
        val pc = Pc("digits").begin()
        assertEquals(State.Digits(pc.digits, "Desk"), session.state)
        pc.send(step("ok"))
        session.confirmDigits()
        val saved = pc.finish()!!
        assertTrue(pc.attempt.paired)
        assertEquals(saved, pcs.find(pc.token!!))
        assertEquals("Desk", saved.name)
        assertEquals(State.Digits(pc.digits, "Desk"), session.state)   // not before the PC shows that it has the token
        assertTrue(pcs.list().isEmpty())
        pc.comesBack()
        assertEquals(listOf(saved), pcs.list())
        assertEquals(State.Done("Desk"), session.state)
        assertFalse(session.isOpen)
        assertEquals(listOf(State.Waiting, State.Digits(pc.digits, "Desk"), State.Done("Desk")), states.toList())
        assertTrue((logs + states.map { "$it" }).none { pc.digits in it || pc.token!!.toHex() in it })
    }

    @Test(timeout = 10000) fun qrEndsWithATokenThatFindAccepts() {
        session.open()
        val pc = Pc("qr").begin()
        assertTrue(session.scanned(secret))
        pc.sendProof()
        assertEquals(PairingProof.proof(secret, "phone", f, pc.np, pc.nh).toHex(), pc.said("proof").getString("mac"))
        assertTrue(pcs.list().isEmpty())
        pc.send(step("ok"))
        assertEquals(pc.finish(), pcs.find(pc.token!!))
        pc.comesBack()
        assertEquals(State.Done("Desk"), session.state)
    }

    @Test(timeout = 10000) fun theProofMayComeBeforeTheScan() {
        session.open()
        val pc = Pc("qr").begin()
        pc.sendProof()
        assertEquals(State.Waiting, session.state)
        assertFalse(pc.attempt.failed)
        session.scanned(secret)
        pc.said("proof")
        pc.send(step("ok"))
        assertNotNull(pc.finish())
    }

    @Test(timeout = 10000) fun theScanMayComeBeforeThePc() {
        session.open()
        session.scanned(secret)
        val pc = Pc("qr").begin()
        pc.sendProof()
        pc.said("proof")
    }

    @Test(timeout = 10000) fun closedWindowRefuses() {
        assertEquals("closed", refused(Pc("digits").start()))
        assertFalse(session.scanned(secret))
        session.confirmDigits()
        assertEquals(State.Closed, session.state)
        session.open()
        session.close()
        assertEquals("closed", refused(Pc("qr").start()))
        assertEquals(State.Closed, session.state)
    }

    @Test(timeout = 10000) fun secondPcGetsBusy() {
        session.open()
        val first = Pc("digits").begin()
        repeat(7) { assertEquals("busy", refused(Pc("digits", "Other").start())) }   // never counts
        assertEquals(State.Digits(first.digits, "Desk"), session.state)
        first.send(step("ok"))
        session.confirmDigits()
        assertNotNull(first.finish())
    }

    @Test(timeout = 10000) fun windowClosesAfter2Minutes() {
        session.open()
        val pc = Pc("digits").begin()
        now += 119_999
        assertTrue(session.isOpen)
        now += 1
        pc.assertFailed("timeout")   // by itself: nothing else is called
        assertEquals(State.Failed("timeout"), session.state)
        assertFalse(session.isOpen)
        assertEquals("closed", refused(Pc("digits").start()))
        session.confirmDigits()
        assertTrue(pcs.list().isEmpty())
    }

    @Test(timeout = 10000) fun anEmptyWindowTellsThatItsTimeIsOver() {
        session.open()
        now += 120_000
        val end = System.nanoTime() + 3_000_000_000
        while (states.size < 2 && System.nanoTime() < end) Thread.sleep(10)
        assertEquals(listOf(State.Waiting, State.Failed("timeout")), states.toList())
        session.open()   // a new window has its own 2 minutes
        now += 119_000
        assertTrue(session.isOpen)
    }

    @Test(timeout = 10000) fun fiveFailuresCloseIt() {
        session.open()
        for (i in 1..5) {
            assertTrue("failure $i", session.isOpen)
            val pc = Pc("digits").begin()
            pc.send(step("proof"))
            pc.assertFailed("wrong")
            assertEquals(State.Failed("wrong"), session.state)
        }
        assertFalse(session.isOpen)
        assertEquals("closed", refused(Pc("qr").start()))
        session.open()
        assertEquals(State.Waiting, session.state)
        Pc("qr").begin()
    }

    @Test(timeout = 10000) fun everyKindOfFailureCounts() {
        session.open()
        Pc("digits").begin().attempt.gone()
        assertEquals(State.Failed("lost"), session.state)
        Pc("digits").begin().send(step("fail").put("reason", "cancelled"))
        assertEquals(State.Failed("cancelled"), session.state)
        Pc("digits").begin().send(step("fail").put("reason", "\u202Enonsense"))
        assertEquals(State.Failed("cancelled"), session.state)
        Pc("digits").begin().attempt.gone()
        repeat(7) { assertEquals("wrong", refused(session.start(byteArrayOf(1, 2, 3), f))) }   // does not
        assertTrue(session.isOpen)
        Pc("digits").begin().send(step("nonce"))
        assertFalse(session.isOpen)
    }

    @Test(timeout = 10000) fun wrongProofSavesNothing() {
        session.open()
        session.scanned(secret)
        val pc = Pc("qr").begin()
        pc.sendProof(other)
        pc.assertFailed("busy")
        val man = Pc("qr").begin()   // the right secret, but another certificate was seen
        session.scanned(secret)
        man.send(step("proof").put("mac", PairingProof.proof(secret, "pc", ByteArray(32), man.np, man.nh).toHex()))
        man.assertFailed("busy")
        val echo = Pc("qr").begin()  // the phone's own kind of proof
        session.scanned(secret)
        echo.send(step("proof").put("mac", PairingProof.proof(secret, "phone", f, echo.np, echo.nh).toHex()))
        echo.assertFailed("busy")
        assertEquals(0, storage.saves)
    }

    @Test(timeout = 10000) fun secretWorksOnce() {
        session.open()
        val pc = Pc("qr").begin()
        session.scanned(secret)
        pc.sendProof()
        pc.said("proof")
        pc.send(step("ok"))
        assertNotNull(pc.finish())
        session.open()
        val again = Pc("qr").begin()
        assertFalse(session.scanned(secret))
        again.sendProof()
        assertFalse(again.attempt.failed)   // still waits for a scan
        assertTrue(session.scanned(other))
        again.assertFailed("busy")
    }

    @Test(timeout = 10000) fun aNewScanCountsOnlyBeforeTheCheck() {
        session.open()
        session.scanned(other)
        assertTrue(session.scanned(secret))   // replaces the first
        val pc = Pc("qr").begin()
        pc.sendProof()
        pc.said("proof")
        assertFalse(session.scanned(other))
        assertTrue(session.scanned(secret))   // the camera sees the same code again
        pc.send(step("ok"))
        assertNotNull(pc.finish())
    }

    @Test(timeout = 10000) fun aScannedCodeStaysForItsPc() {
        session.open()
        session.scanned(secret)
        repeat(7) {   // other PCs, or somebody who guesses: none of them is a failure
            val bad = Pc("qr").begin()
            bad.sendProof(other)
            bad.assertFailed("busy")
        }
        assertEquals(State.Waiting, session.state)
        assertTrue(session.isOpen)
        val right = Pc("qr").begin()
        right.sendProof()
        right.said("proof")
        assertEquals("busy", refused(Pc("qr", "Other").start()))   // now it has the place
    }

    @Test(timeout = 10000) fun aPcThatWaitsForItsScanDoesNotBlockOthers() {
        session.open()
        val idle = Pc("qr", "Idle").begin()
        idle.sendProof(other)
        val byQr = Pc("qr").begin()
        idle.assertFailed("busy")
        val byDigits = Pc("digits").begin()
        byQr.assertFailed("busy")
        assertEquals("busy", refused(Pc("qr", "Idle").start()))
        byDigits.send(step("ok"))
        session.confirmDigits()
        assertNotNull(byDigits.finish())
    }

    @Test(timeout = 10000) fun waitingPcsThatLeaveAreNoFailures() {
        session.open()
        repeat(7) { Pc("qr").begin().attempt.gone() }
        repeat(7) { Pc("qr").begin().send(step("fail").put("reason", "cancelled")) }
        assertEquals(State.Waiting, session.state)
        assertTrue(session.isOpen)
    }

    @Test(timeout = 10000) fun aCodeWithoutItsPcIsGivenUp() {
        session.open()
        session.scanned(secret)
        now += 9_000
        session.scanned(secret)   // the camera sees it again: the time goes on
        now += 1_000
        assertEquals(State.Failed("no_pc"), session.state)
        assertTrue(session.isOpen)
        session.open()
        assertEquals(State.Waiting, session.state)
        val pc = Pc("qr").begin()
        pc.sendProof()
        assertTrue(session.scanned(secret))
        pc.said("proof")
        now += 20_000   // a code that was checked has no such limit
        assertEquals(State.Waiting, session.state)
    }

    @Test(timeout = 10000) fun aPcThatNeverComesBackIsDropped() {
        val pc = readyPc()
        assertNotNull(pc.finish())   // the network took the token, and lost it
        assertTrue(pcs.list().isEmpty())
        assertTrue(PairedPcs(storage).find(pc.token!!) == null)   // also not after a restart
        now += 10_000
        val end = System.nanoTime() + 3_000_000_000
        while (session.state !is State.Failed && System.nanoTime() < end) Thread.sleep(10)
        assertEquals(State.Failed("lost"), session.state)
        assertNull(pcs.find(pc.token!!))
        assertTrue(State.Done("Desk") !in states)
    }

    @Test(timeout = 10000) fun aPcThatCameBackStays() {
        val pc = readyPc()
        assertNotNull(pc.finish())
        pc.comesBack()
        now += 60_000
        Thread.sleep(600)
        assertEquals(State.Done("Desk"), session.state)
        assertEquals(1, pcs.list().size)
        assertNotNull(PairedPcs(storage).find(pc.token!!))
    }

    @Test(timeout = 10000) fun digitsNeedBothSides() {
        session.open()
        val onlyPc = Pc("digits").begin()
        onlyPc.send(step("ok"))
        onlyPc.attempt.gone()
        assertNull(onlyPc.attempt.next())
        session.confirmDigits()   // too late, and not for the next one
        val onlyUser = Pc("digits").begin()
        session.confirmDigits()
        onlyUser.attempt.gone()
        assertNull(onlyUser.attempt.next())
        val third = Pc("digits").begin()
        third.send(step("ok"))
        session.close()
        third.assertFailed("cancelled")
        assertEquals(0, storage.saves)
    }

    @Test(timeout = 10000) fun aTapCountsOnlyForTheDigitsThatWereShown() {
        session.open()
        val first = Pc("digits").begin()
        first.attempt.gone()
        val second = Pc("digits").begin()
        second.send(step("ok"))
        session.confirmDigits(first.digits)
        assertEquals(State.Digits(second.digits, "Desk"), session.state)
        session.confirmDigits(second.digits)
        assertNotNull(second.finish())
    }

    @Test(timeout = 10000) fun confirmingBeforeTheDigitsDoesNotCount() {
        session.open()
        val pc = Pc("digits")
        pc.start()
        session.confirmDigits()
        pc.said("commit")
        pc.send(step("nonce").put("np", pc.np.toHex()))
        pc.nh = hexBytes(pc.said("nonce").getString("nh"), 32)!!
        pc.send(step("ok"))
        assertEquals(State.Digits(pc.digits, "Desk"), session.state)
        session.close()
        pc.assertFailed("cancelled")
    }

    private fun readyPc(): Pc {
        session.open()
        return Pc("digits").begin().also {
            it.send(step("ok"))
            session.confirmDigits()
        }
    }

    @Test(timeout = 10000) fun droppedLinkBeforeTokenIsWrittenSavesNothing() {
        val writeFails = readyPc()
        assertNull(writeFails.finish { throw IOException("reset") })
        assertNull(writeFails.attempt.next())
        assertTrue(pcs.list().isEmpty())
        assertEquals(State.Failed("lost"), session.state)

        val droppedMeanwhile = readyPc()   // the write works, but the PC was gone already
        assertNull(droppedMeanwhile.finish { droppedMeanwhile.attempt.gone() })
        assertTrue(pcs.list().isEmpty())
        assertTrue("the next one works", session.isOpen)

        val droppedBefore = readyPc()
        storage.onSave = { storage.onSave = {}; droppedBefore.attempt.gone() }
        var sent = false
        assertNull(droppedBefore.finish { sent = true })
        assertFalse(sent)
        assertTrue(pcs.list().isEmpty())
        assertEquals(0, JSONObject(storage.text!!).getJSONArray("pcs").length())
    }

    @Test(timeout = 10000) fun closingWhileThePcIsSavedSavesNothing() {
        val pc = readyPc()
        storage.onSave = { storage.onSave = {}; session.close() }
        var sent = false
        assertNull(pc.finish { sent = true })
        assertFalse(sent)
        pc.assertFailed("cancelled")
        assertTrue(pcs.list().isEmpty())
        assertEquals(State.Closed, session.state)
    }

    @Test(timeout = 10000) fun closingWhileTheTokenIsSentIsTooLate() {
        val pc = readyPc()
        assertNotNull(pc.finish { session.close(); now += 200_000; pc.token = hexBytes(it.getString("token"), 32) })
        assertNotNull(pcs.find(pc.token!!))
        pc.comesBack()
        assertEquals(State.Done("Desk"), session.state)
        assertFalse(session.isOpen)
    }

    @Test(timeout = 10000) fun aFailedDiskSavesNothing() {
        val pc = readyPc()
        storage.works = false
        assertNull(pc.finish())
        pc.assertFailed("cancelled")
        assertNull(pc.token)
        assertEquals(State.Failed("not_saved"), session.state)
    }

    @Test(timeout = 10000) fun aFullListRefuses() {
        repeat(20) { pcs.add("PC $it") }
        session.open()
        repeat(7) { assertEquals("full", refused(Pc("digits").start())) }
        assertEquals(State.Failed("full"), session.state)
        assertTrue(session.isOpen)
        pcs.remove(pcs.list()[0].id)
        val pc = Pc("digits").begin()
        pc.send(step("ok"))
        session.confirmDigits()
        pcs.add("another")   // took the last place meanwhile
        assertNull(pc.finish())
        pc.assertFailed("full")
        assertEquals(20, pcs.list().size)
    }

    @Test(timeout = 10000) fun stepsOutOfOrderFail() {
        val np = "00".repeat(32)
        val qr = listOf(step("ok"), step("nonce").put("np", np), step("start").put("how", "qr").put("name", "x").put("np", np),
            step("proof"), step("proof").put("mac", "AA".repeat(32)), step("token").put("token", np), JSONObject())
        for (json in qr) {
            session.close(); session.open()
            val pc = Pc("qr").begin()
            session.scanned(secret)
            pc.send(json)
            pc.assertFailed("wrong")
        }
        for (json in listOf(step("ok"), step("proof").put("mac", np), step("nonce"), step("nonce").put("np", "00"))) {
            session.close(); session.open()
            val pc = Pc("digits")
            pc.start()
            pc.said("commit")
            pc.send(json)
            pc.assertFailed("wrong")
        }
        for (repeat in listOf("nonce", "ok")) {   // a step twice
            session.close(); session.open()
            val pc = Pc("digits").begin()
            if (repeat == "ok") pc.send(step("ok"))
            pc.send(step(repeat).put("np", np))
            pc.assertFailed("wrong")
        }
        val starts = listOf(step("ok"), step("start"), step("start").put("how", "qr").put("name", "x"),
            step("start").put("how", "code").put("name", "x"), step("start").put("how", "digits").put("name", 5))
        for (json in starts) {
            session.close(); session.open()
            assertEquals("$json", "wrong", refused(session.start(bytes(json), f)))
        }
        assertEquals(0, storage.saves)
    }

    @Test(timeout = 10000) fun thePcsNameIsCleaned() {
        session.open()
        val pc = Pc("digits", "De\u202Esk\n" + "x".repeat(100)).begin()
        val shown = "Desk" + "x".repeat(56)
        assertEquals(shown, (session.state as State.Digits).pcName)
        pc.send(step("ok"))
        session.confirmDigits()
        assertEquals(shown, pc.finish()!!.name)
    }

    @Test(timeout = 10000) fun theListenerIsCalledOutsideTheLock() {
        val answered = CountDownLatch(1)
        session.onState = { s ->
            states.add(s)
            if (s == State.Waiting) {
                Thread { session.state; answered.countDown() }.start()
                assertTrue("the lock is held", answered.await(3, TimeUnit.SECONDS))
                session.close()   // and it may call back
            }
        }
        session.open()
        assertEquals(0, answered.count)
        assertEquals(listOf(State.Waiting, State.Closed), states.toList())
    }
}
