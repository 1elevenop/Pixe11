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
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class StreamServerTest {
    private class FakeListener : ServerListener {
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
        override fun onAuthFailures(failures: Int, wrongCode: Boolean) {
            this.failures.add(failures)
            wrongFlags.add(wrongCode)
        }
        override fun newPairingCode(): String? { rotatedAt.add(failures.size); return nextCode }  // count already reported
    }

    private class TestClient(port: Int) {
        val socket = Socket("127.0.0.1", port).also { it.soTimeout = 3000 }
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
        port = 0, code = "1234", listener = listener, authTimeoutMs = 500, clock = { now }
    )
    private val clients = mutableListOf<TestClient>()

    private fun started() { server.start() }

    private fun client(port: Int = server.localPort): TestClient = TestClient(port).also { clients.add(it) }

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

    private fun badAuth(code: String = "0000"): String {
        val bad = client()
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
    }

    @Test(timeout = 20000)
    fun concurrentWrongCodesAreReportedInOrder() {
        // Regression: the count was reported outside the auth lock, so a slower thread could
        // persist an older (smaller) count after a newer one.
        val wide = StreamServer(
            port = 0, code = "1234", listener = listener, authTimeoutMs = 2000, clock = { now },
            throttle = AuthThrottle(failuresPerLockout = 1000, rotateAfter = 1000),
        )
        wide.start()
        try {
            val n = 16
            val threads = List(n) {
                Thread {
                    val c = TestClient(wide.localPort)
                    try { c.auth("0000"); c.read() } catch (_: Exception) {} finally { c.close() }
                }
            }
            threads.forEach { it.start() }
            threads.forEach { it.join() }
            // Every reported count is one more than the last: never an older count after a newer one.
            // (Not asserting all n arrived: under load a connection can be refused before its AUTH.)
            val got = listener.failures.toList()
            assertTrue("too few attempts reached the server: $got", got.size >= n / 2)
            assertEquals((1..got.size).toList(), got)
        } finally {
            wide.stop()
        }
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
        started()
        repeat(4) {
            repeat(5) { badAuth() }
            now += 3_600_000   // sit out each lockout
        }
        assertEquals(listOf(20), listener.rotatedAt)
        assertEquals("5678", server.code)
        assertEquals("bad_code", JSONObject(badAuth("1234")).getString("reason"))   // old code is dead
        val c = client()
        c.auth("5678")
        assertEquals(MsgType.AUTH_OK, c.read().first)
    }

    @Test(timeout = 10000)
    fun fifthConcurrentUnauthenticatedSocketIsClosed() {
        val s2 = StreamServer(port = 0, code = "1234", listener = listener, authTimeoutMs = 5000)
        try {
            s2.start()
            repeat(4) { client(s2.localPort) }
            val fifth = client(s2.localPort)
            assertEof(fifth)
        } finally {
            s2.stop()
        }
    }

    @Test(timeout = 10000)
    fun oversizePreAuthHeaderIsRejectedWithoutReadingBody() {
        val s2 = StreamServer(port = 0, code = "1234", listener = listener, authTimeoutMs = 5000)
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
