package dev.phonecam.net

import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.EOFException
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class StreamServerTest {
    private class FakeListener : ServerListener {
    val oldRefused = java.util.concurrent.atomic.AtomicInteger()
    override fun onOldRefused() { oldRefused.incrementAndGet() }
        val authed = LinkedBlockingQueue<Unit>()
        val gone = LinkedBlockingQueue<Unit>()
        val keyframes = LinkedBlockingQueue<Unit>()
        val controls = LinkedBlockingQueue<JSONObject>()
        override fun onClientAuthed() { authed.add(Unit) }
        override fun onControl(msg: JSONObject) { controls.add(msg) }
        override fun onClientGone() { gone.add(Unit) }
        override fun onKeyframeNeeded() { keyframes.add(Unit) }
        override fun helloJson(): JSONObject = JSONObject().put("device", "test-phone")
        val failures = java.util.Collections.synchronizedList(mutableListOf<Int>())
        val rotatedAt = java.util.Collections.synchronizedList(mutableListOf<Int>())
        @Volatile var nextCode: String? = null
        val wrongFlags = java.util.Collections.synchronizedList(mutableListOf<Boolean>())
        val sharedUsed = java.util.Collections.synchronizedList(mutableListOf<Int>())
        override fun onAuthFailures(failures: Int, sharedUsed: Int, wrongCode: Boolean) {
            this.failures.add(failures)
            this.sharedUsed.add(sharedUsed)
            wrongFlags.add(wrongCode)
        }
        override fun newPairingCode(): String? { rotatedAt.add(failures.size); return nextCode }  // count already reported
    }

    /** A client whose connection comes [from] this address (all of 127.x.x.x is this computer). */
    private class TestClient(port: Int, from: String = "127.0.0.1") {
        val socket = Socket("127.0.0.1", port, InetAddress.getByName(from), 0).also { it.soTimeout = 3000 }
        private val reader = FrameReader(socket.getInputStream())
        fun send(type: MsgType, payload: ByteArray) {
            socket.getOutputStream().write(Protocol.frame(type, payload))
            socket.getOutputStream().flush()
        }
        fun auth(code: String) = send(
            MsgType.AUTH,
            JSONObject().put("code", code).put("client", "phonecam-pc").put("version", 1).toString().toByteArray()
        )
        fun read() = reader.read()
        fun close() = try { socket.close() } catch (_: Exception) {}
    }

    private val listener = FakeListener()
    private var now = 0L
    private val server = StreamServer(
        allowOld = { true }, port = 0, code = "1234", listener = listener, authTimeoutMs = 500, clock = { now }
    )
    private val clients = mutableListOf<TestClient>()

    private fun started() { server.start() }

    private fun client(port: Int = server.localPort, from: String = "127.0.0.1"): TestClient =
        TestClient(port, from).also { clients.add(it) }

    private fun authedClient(): TestClient {
        val c = client()
        c.auth("1234")
        assertEquals(MsgType.AUTH_OK, c.read().first)
        assertEquals(MsgType.HELLO, c.read().first)
        assertNotNull(listener.authed.poll(3, TimeUnit.SECONDS))
        return c
    }

    private fun assertEof(c: TestClient) {
        try {
            c.read()
            fail("expected EOF")
        } catch (_: EOFException) {
        } catch (_: SocketException) {
        }
    }

    @After fun tearDown() {
        clients.forEach { it.close() }
        server.stop()
    }

    @Test(timeout = 10000)
    fun wrongCodeGetsAuthFail() {
        started()
        val c = client()
        c.auth("9999")
        val (type, payload) = c.read()
        assertEquals(MsgType.AUTH_FAIL, type)
        assertEquals("bad_code", JSONObject(String(payload)).getString("reason"))
        assertEof(c)
        assertFalse(server.clientConnected)
    }

    @Test(timeout = 10000)
    fun rightCodeGetsHelloAndConfig() {
        started()
        server.setConfig(JSONObject().put("codec", "h264").put("width", 1920))
        val c = client()
        c.auth("1234")
        val (t1, p1) = c.read()
        assertEquals(MsgType.AUTH_OK, t1)
        assertEquals(0, p1.size)
        val (t2, p2) = c.read()
        assertEquals(MsgType.HELLO, t2)
        assertEquals("test-phone", JSONObject(String(p2)).getString("device"))
        val (t3, p3) = c.read()
        assertEquals(MsgType.CONFIG, t3)
        assertEquals(1920, JSONObject(String(p3)).getInt("width"))
        assertNotNull(listener.authed.poll(3, TimeUnit.SECONDS))
        assertNotNull(listener.keyframes.poll(3, TimeUnit.SECONDS))
        assertTrue(server.clientConnected)
    }

    @Test(timeout = 10000)
    fun configChangeIsBroadcastToConnectedClient() {
        started()
        val c = authedClient()
        server.setConfig(JSONObject().put("width", 1280))
        val (type, payload) = c.read()
        assertEquals(MsgType.CONFIG, type)
        assertEquals(1280, JSONObject(String(payload)).getInt("width"))
    }

    @Test(timeout = 10000)
    fun keyframePrependsCodecConfig() {
        started()
        val csd = byteArrayOf(0, 0, 0, 1, 0x67, 1, 2, 0, 0, 0, 1, 0x68, 3)
        server.setCodecConfig(csd)
        val c = authedClient()
        val idr = byteArrayOf(0, 0, 0, 1, 0x65, 9, 9)
        server.sendVideo(true, 1234L, idr)
        val (type, payload) = c.read()
        assertEquals(MsgType.VIDEO, type)
        assertEquals(1, payload[0].toInt() and 1)
        assertEquals(1234L, ByteBuffer.wrap(payload, 1, 8).long)
        assertArrayEquals(csd + idr, payload.copyOfRange(9, payload.size))
    }

    @Test(timeout = 10000)
    fun keyframeAlreadyStartingWithCsdIsNotDoubled() {
        started()
        val csd = byteArrayOf(0, 0, 0, 1, 0x67, 1)
        server.setCodecConfig(csd)
        val c = authedClient()
        val keyed = csd + byteArrayOf(0, 0, 0, 1, 0x65, 5)
        server.sendVideo(true, 1L, keyed)
        val (_, payload) = c.read()
        assertArrayEquals(keyed, payload.copyOfRange(9, payload.size))
    }

    @Test(timeout = 10000)
    fun deltaFramesAndAudioAreForwarded() {
        started()
        val c = authedClient()
        server.sendVideo(true, 1L, byteArrayOf(1))
        assertEquals(MsgType.VIDEO, c.read().first)
        server.sendVideo(false, 2L, byteArrayOf(2))
        val (t, p) = c.read()
        assertEquals(MsgType.VIDEO, t)
        assertEquals(0, p[0].toInt() and 1)
        server.sendAudio(77L, ByteArray(960))
        val (ta, pa) = c.read()
        assertEquals(MsgType.AUDIO, ta)
        assertEquals(77L, ByteBuffer.wrap(pa, 0, 8).long)
        assertEquals(968, pa.size)
        server.sendJson(MsgType.STATUS, JSONObject().put("battery", 80))
        val (ts, ps) = c.read()
        assertEquals(MsgType.STATUS, ts)
        assertEquals(80, JSONObject(String(ps)).getInt("battery"))
    }

    @Test(timeout = 10000)
    fun deltaFramesBeforeFirstKeyframeAreSkipped() {
        started()
        val c = authedClient()
        server.sendVideo(false, 1L, byteArrayOf(1))
        server.sendVideo(true, 2L, byteArrayOf(2))
        val (_, payload) = c.read()
        assertEquals(2L, ByteBuffer.wrap(payload, 1, 8).long)
    }

    @Test(timeout = 10000)
    fun sendsAreNoOpsWithoutClient() {
        started()
        server.sendVideo(true, 1L, byteArrayOf(1))
        server.sendAudio(1L, ByteArray(4))
        server.sendJson(MsgType.STATUS, JSONObject())
        assertFalse(server.clientConnected)
        // A client connecting later must not receive anything buffered from before.
        val c = authedClient()
        c.socket.soTimeout = 300
        try {
            c.read()
            fail("unexpected frame")
        } catch (_: SocketTimeoutException) {
        }
    }

    @Test(timeout = 10000)
    fun failedAuthDoesNotDisturbCurrentClient() {
        started()
        val good = authedClient()
        val bad = client()
        bad.auth("0000")
        assertEquals(MsgType.AUTH_FAIL, bad.read().first)
        assertEof(bad)
        assertTrue(server.clientConnected)
        server.sendVideo(true, 5L, byteArrayOf(1))
        assertEquals(MsgType.VIDEO, good.read().first)
        assertNull(listener.gone.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test(timeout = 10000)
    fun garbageFirstFrameDoesNotDisturbCurrentClient() {
        started()
        val good = authedClient()
        val bad = client()
        bad.socket.getOutputStream().write(byteArrayOf(99, 0, 0, 0, 0))
        assertEof(bad)
        server.sendVideo(true, 5L, byteArrayOf(1))
        assertEquals(MsgType.VIDEO, good.read().first)
    }

    @Test(timeout = 10000)
    fun newAuthedClientReplacesOldOne() {
        started()
        val old = authedClient()
        val fresh = authedClient()
        assertEof(old)
        server.sendVideo(true, 9L, byteArrayOf(1))
        assertEquals(MsgType.VIDEO, fresh.read().first)
        assertTrue(server.clientConnected)
        assertNull(listener.gone.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test(timeout = 10000)
    fun controlMessagesReachListener() {
        started()
        val c = authedClient()
        c.send(MsgType.CONTROL, """{"cmd":"zoom","ratio":2.5}""".toByteArray())
        val msg = listener.controls.poll(3, TimeUnit.SECONDS)
        assertNotNull(msg)
        assertEquals("zoom", msg!!.getString("cmd"))
        assertEquals(2.5, msg.getDouble("ratio"), 0.0)
    }

    @Test(timeout = 10000)
    fun malformedControlJsonIsIgnored() {
        started()
        val c = authedClient()
        c.send(MsgType.CONTROL, "not json".toByteArray())
        c.send(MsgType.CONTROL, """{"cmd":"keyframe"}""".toByteArray())
        assertEquals("keyframe", listener.controls.poll(3, TimeUnit.SECONDS)!!.getString("cmd"))
        assertTrue(server.clientConnected)
    }

    @Test(timeout = 10000)
    fun clientDisconnectReportsGoneAndClearsConnected() {
        started()
        val c = authedClient()
        c.close()
        assertNotNull(listener.gone.poll(3, TimeUnit.SECONDS))
        assertFalse(server.clientConnected)
    }

    @Test(timeout = 10000)
    fun silentConnectionIsClosedAfterAuthTimeout() {
        started()
        val c = client()
        assertEof(c)   // server closes after 500 ms without AUTH
        assertFalse(server.clientConnected)
    }

    @Test(timeout = 10000)
    fun stopClosesEverythingAndFreesPort() {
        started()
        val c = authedClient()
        val idle = client()
        val port = server.localPort
        server.stop()
        assertEof(c)
        assertEof(idle)
        assertFalse(server.clientConnected)
        Socket().use { s ->
            try {
                s.connect(InetSocketAddress("127.0.0.1", port), 500)
                fail("should be refused")
            } catch (_: IOException) {
            }
        }
        server.stop()   // idempotent
    }

    private fun badAuth(code: String = "0000", from: String = "127.0.0.1"): String {
        val bad = client(from = from)
        bad.auth(code)
        val (t, p) = bad.read()
        assertEquals(MsgType.AUTH_FAIL, t)
        assertEof(bad)
        return String(p)
    }

    @Test(timeout = 10000)
    fun rateLimitsAfterFiveBadCodesThenRecovers() {
        started()
        repeat(5) { assertEquals("bad_code", JSONObject(badAuth()).getString("reason")) }
        assertEquals(5, listener.failures.last())
        val locked = JSONObject(badAuth("1234"))   // right code, but locked out
        assertEquals("rate_limited", locked.getString("reason"))
        assertEquals(30, locked.getInt("retry_after_s"))
        assertFalse(server.clientConnected)
        assertEquals(5, listener.failures.size)    // a refused attempt is not counted
        now += 30_000
        authedClient()
        assertTrue(server.clientConnected)
        assertEquals(0, listener.failures.last())  // success resets the count
        assertEquals(List(5) { true } + false, listener.wrongFlags.toList())
        assertEquals(listOf(1, 2, 3, 4, 5, 5), listener.sharedUsed.toList())   // a success gives nothing back
    }

    @Test(timeout = 10000)
    fun wrongCodesFromOneAddressDoNotBlockAnother() {
        started()
        repeat(5) { assertEquals("bad_code", JSONObject(badAuth(from = "127.0.0.2")).getString("reason")) }
        authedClient()   // from 127.0.0.1
        val locked = JSONObject(badAuth("1234", from = "127.0.0.2"))
        assertEquals("rate_limited", locked.getString("reason"))
        assertEquals(30, locked.getInt("retry_after_s"))
        assertTrue(server.clientConnected)
    }

    @Test(timeout = 20000)
    fun pairedAddressReconnectsWhileTheSharedLimitIsUsedUp() {
        val s2 = StreamServer(
            allowOld = { true }, port = 0, code = "1234", listener = listener, clock = { now }, gate = AuthGate(burst = 2, reserve = 0),
        )
        fun answer(code: String, from: String): MsgType {
            val c = client(s2.localPort, from)
            c.auth(code)
            return c.read().first
        }
        try {
            s2.start()
            assertEquals(MsgType.AUTH_OK, answer("1234", "127.0.0.1"))   // its first code, with no wrong one before
            repeat(2) { assertEquals(MsgType.AUTH_FAIL, answer("0000", "127.0.0.${it + 2}")) }
            assertEquals(MsgType.AUTH_FAIL, answer("1234", "127.0.0.4"))   // a new address waits
            assertEquals(MsgType.AUTH_OK, answer("1234", "127.0.0.1"))
            now += 720_000
            assertEquals(MsgType.AUTH_OK, answer("1234", "127.0.0.4"))
        } finally {
            s2.stop()
        }
    }

    /** A server that starts [offMs] after [used] shared tries were saved. [block] gets the answer to a code. */
    private fun afterRestart(used: Int, offMs: Long, block: ((code: String, from: String) -> Pair<MsgType, String>) -> Unit) {
        val gate = AuthGate(initialUsed = AuthGate.usedAtStart(used, savedAt = 0, wallNow = offMs), startedAt = now)
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = listener, clock = { now }, gate = gate)
        try {
            s2.start()
            block { code, from ->
                val c = client(s2.localPort, from)
                c.auth(code)
                c.read().let { (type, payload) -> type to String(payload) }
            }
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun usbAddressPairsAfterARestartWhenAnotherAddressGuessedFirst() {
        afterRestart(used = 60, offMs = 2_160_000) { answer ->   // 3 tries came back
            repeat(2) { assertEquals("bad_code", JSONObject(answer("0000", "127.0.0.2").second).getString("reason")) }
            val refused = JSONObject(answer("0000", "127.0.0.2").second)   // the last try is not for this address
            assertEquals("rate_limited", refused.getString("reason"))
            assertEquals(MsgType.AUTH_OK, answer("1234", "127.0.0.1").first)
        }
    }

    @Test(timeout = 10000)
    fun pcWithAnOldCodeCanStillPairFromTheReserve() {
        afterRestart(used = 55, offMs = 0) { answer ->
            repeat(2) { assertEquals("bad_code", JSONObject(answer("0000", "127.0.0.2").second).getString("reason")) }
            assertEquals("bad_code", JSONObject(answer("4321", "127.0.0.1").second).getString("reason"))
            assertEquals(MsgType.AUTH_OK, answer("1234", "127.0.0.1").first)
            assertEquals("rate_limited", JSONObject(answer("1234", "127.0.0.2").second).getString("reason"))
        }
    }

    @Test(timeout = 10000)
    fun reportedWaitIsAtMostAnHour() {
        afterRestart(used = 58, offMs = 0) { answer ->
            fun wait() = JSONObject(answer("0000", "127.0.0.2").second).optInt("retry_after_s")
            repeat(2) { assertEquals(0, wait()) }   // the last two tries
            assertEquals(3600, wait())     // the true wait is 72 minutes
            now += 3_600_000
            assertEquals(720, wait())
            now += 719_001
            assertEquals(1, wait())
            now += 999
            assertEquals(0, wait())
        }
    }

    @Test(timeout = 10000)
    fun wrongCodeIsReportedBeforeItsAnswer() {
        // The service saves the count in this call, so nobody gets an answer to a try that is not saved.
        val reported = CountDownLatch(1)
        val slow = object : ServerListener by listener {
            override fun onAuthFailures(failures: Int, sharedUsed: Int, wrongCode: Boolean) {
                Thread.sleep(300)
                reported.countDown()
            }
        }
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = slow, clock = { now })
        try {
            s2.start()
            val c = client(s2.localPort)
            c.auth("0000")
            assertEquals(MsgType.AUTH_FAIL, c.read().first)
            assertEquals(0L, reported.count)
        } finally {
            s2.stop()
        }
    }

    /** The AUTH_FAIL reasons that [n] wrong codes get, all sent at the same moment from one address. */
    private fun reasonsForParallelWrongCodes(n: Int, gate: AuthGate): List<String> {
        val wide = StreamServer(
            allowOld = { true }, port = 0, code = "1234", listener = listener, authTimeoutMs = 15_000, clock = { now },
            gate = gate, maxPreAuthPerAddress = n,
        )
        wide.start()
        try {
            val open = List(n) { client(wide.localPort) }
            val go = CountDownLatch(1)
            val reasons = LinkedBlockingQueue<String>()
            val threads = open.map { c ->
                Thread {
                    go.await()
                    reasons.add(
                        try {
                            c.auth("0000")
                            JSONObject(String(c.read().second)).getString("reason")
                        } catch (e: Exception) {
                            e.toString()
                        }
                    )
                }.also { it.start() }
            }
            go.countDown()
            threads.forEach { it.join() }
            return reasons.toList()
        } finally {
            wide.stop()
        }
    }

    @Test(timeout = 20000)
    fun concurrentWrongCodesAreReportedInOrder() {
        // Every reported count is one more than the last: never an older count after a newer one.
        val gate = AuthGate(burst = 1000, newThrottle = { AuthThrottle(failuresPerLockout = 1000) })
        assertEquals(List(16) { "bad_code" }, reasonsForParallelWrongCodes(16, gate))
        assertEquals((1..16).toList(), listener.failures.toList())
        assertEquals((1..16).toList(), listener.sharedUsed.toList())
    }

    @Test(timeout = 20000)
    fun parallelConnectionsGetNoExtraTries() {
        val reasons = reasonsForParallelWrongCodes(16, AuthGate())
        assertEquals(mapOf("bad_code" to 5, "rate_limited" to 11), reasons.groupingBy { it }.eachCount())
        assertEquals((1..5).toList(), listener.failures.toList())
    }

    @Test(timeout = 10000)
    fun lockoutEscalatesAndSlowGuessingStillCounts() {
        started()
        repeat(4) { badAuth(); now += 61_000 }      // slow guessing: no sliding window to hide in
        badAuth()
        assertEquals(30, JSONObject(badAuth("1234")).getInt("retry_after_s"))
        now += 30_000
        repeat(5) { badAuth() }
        assertEquals(60, JSONObject(badAuth("1234")).getInt("retry_after_s"))   // doubled
        now += 59_000
        assertEquals(1, JSONObject(badAuth("1234")).getInt("retry_after_s"))
        now += 1_000
        authedClient()
    }

    @Test(timeout = 20000)
    fun codeRotatesAfterTwentyFailures() {
        listener.nextCode = "5678"
        val s2 = StreamServer(
            allowOld = { true }, port = 0, code = "1234", listener = listener, clock = { now }, gate = AuthGate(rotateAfter = 20),
        )
        fun answer(code: String): Pair<MsgType, String> {
            val c = client(s2.localPort)
            c.auth(code)
            return c.read().let { (type, payload) -> type to String(payload) }
        }
        try {
            s2.start()
            repeat(4) {
                repeat(5) { assertEquals(MsgType.AUTH_FAIL, answer("0000").first) }
                now += 3_600_000   // sit out each lockout
            }
            assertEquals(listOf(20), listener.rotatedAt)
            assertEquals("5678", s2.code)
            assertEquals("bad_code", JSONObject(answer("1234").second).getString("reason"))   // old code is dead
            assertEquals(MsgType.AUTH_OK, answer("5678").first)
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun oldCodeDoesNotPairWhileTheCodeChanges() {
        val changing = CountDownLatch(1)
        val slow = object : ServerListener by listener {
            override fun newPairingCode(): String {
                changing.countDown()
                Thread.sleep(300)
                return "5678"
            }
        }
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = slow, clock = { now }, gate = AuthGate(rotateAfter = 1))
        try {
            s2.start()
            client(s2.localPort).auth("0000")
            assertTrue(changing.await(3, TimeUnit.SECONDS))
            val c = client(s2.localPort, "127.0.0.2")   // while the code changes
            c.auth("1234")
            val (type, payload) = c.read()
            assertEquals(MsgType.AUTH_FAIL, type)
            assertEquals("bad_code", JSONObject(String(payload)).getString("reason"))
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun silentConnectionsFromOneAddressDoNotBlockAnother() {
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = listener, authTimeoutMs = 8000)
        try {
            s2.start()
            repeat(2) { client(s2.localPort, "127.0.0.2") }
            assertEof(client(s2.localPort, "127.0.0.2"))
            val c = client(s2.localPort)
            c.auth("1234")
            assertEquals(MsgType.AUTH_OK, c.read().first)
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 20000)
    fun answeredConnectionFreesItsPlaceBeforeTheAnswer() {
        val s2 = StreamServer(
            allowOld = { true }, port = 0, code = "1234", listener = listener, clock = { now }, maxPreAuthPerAddress = 1,
            gate = AuthGate(burst = 1000, newThrottle = { AuthThrottle(failuresPerLockout = 1000) }),
        )
        try {
            s2.start()
            repeat(300) {   // each one connects as soon as the last one has its answer
                val c = client(s2.localPort)
                c.auth("0000")
                assertEquals(MsgType.AUTH_FAIL, c.read().first)
            }
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun seventeenthSilentConnectionIsClosed() {
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = listener, authTimeoutMs = 8000)
        try {
            s2.start()
            val silent = List(16) { client(s2.localPort, "127.0.0.${it / 2 + 2}") }
            assertEof(client(s2.localPort))
            silent[0].auth("1234")   // a pairing frees its place
            assertEquals(MsgType.AUTH_OK, silent[0].read().first)
            silent[0].close()
            val c = client(s2.localPort)
            c.auth("1234")
            assertEquals(MsgType.AUTH_OK, c.read().first)
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun oversizePreAuthHeaderIsRejectedWithoutReadingBody() {
        val s2 = StreamServer(allowOld = { true }, port = 0, code = "1234", listener = listener, authTimeoutMs = 5000)
        try {
            s2.start()
            val c = client(s2.localPort)
            // AUTH header claiming 2000 bytes (> 1 KiB cap); no body is ever sent.
            c.socket.getOutputStream().write(byteArrayOf(MsgType.AUTH.id.toByte(), 0, 0, 0x07, 0xD0.toByte()))
            c.socket.getOutputStream().flush()
            assertEof(c)
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 20000)
    fun stalledWriterIsDeclaredDeadAndReportsGone() {
        started()
        val c = authedClient()   // never reads again, so the writer eventually blocks
        val chunk = ByteArray(64 * 1024)
        repeat(1000) { server.sendAudio(it.toLong(), chunk) }   // far more than socket buffers hold
        assertTrue(server.clientConnected)
        now += 3001
        server.sendAudio(0L, ByteArray(16))
        assertNotNull(listener.gone.poll(3, TimeUnit.SECONDS))
        assertFalse(server.clientConnected)
        c.close()
    }
}
