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
import java.io.IOException
import java.io.InputStream
import java.io.PushbackInputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.X509Certificate
import java.util.Collections
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLHandshakeException
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509ExtendedTrustManager

class StreamServerTlsTest {
    private class FakeListener : ServerListener {
        val authed = LinkedBlockingQueue<Unit>()
        val gone = LinkedBlockingQueue<Unit>()
        val controls = LinkedBlockingQueue<JSONObject>()
        val failures = LinkedBlockingQueue<Int>()
        override fun onClientAuthed() { authed.add(Unit) }
        override fun onControl(msg: JSONObject) { controls.add(msg) }
        override fun onClientGone() { gone.add(Unit) }
        override fun onKeyframeNeeded() {}
        override fun helloJson(): JSONObject = JSONObject().put("device", "test-phone")
        override fun onAuthFailures(failures: Int, sharedUsed: Int, wrongCode: Boolean) { this.failures.add(failures) }
    }

    /** Java has no MSG_PEEK: an accepted socket whose first byte can be put back stands in for it. */
    private class PeekSocket : Socket() {
        private var pushback: PushbackInputStream? = null
        @Synchronized override fun getInputStream(): InputStream = pushback()
        @Synchronized fun pushback(): PushbackInputStream =
            pushback ?: PushbackInputStream(super.getInputStream(), 1).also { pushback = it }
    }

    private class PeekServerSocket : ServerSocket() {
        override fun accept(): Socket = PeekSocket().also { implAccept(it) }
    }

    private class TestFirstByte : FirstByte {
        /** Per released socket: was it closed by then? */
        val released = LinkedBlockingQueue<Boolean>()
        override fun peek(s: Socket): Int {
            val input = (s as PeekSocket).pushback()
            return input.read().also { if (it >= 0) input.unread(it) }
        }
        override fun release(s: Socket) { released.add(s.isClosed) }
    }

    private object TrustAll : X509ExtendedTrustManager() {
        override fun checkClientTrusted(c: Array<X509Certificate>, a: String) {}
        override fun checkServerTrusted(c: Array<X509Certificate>, a: String) {}
        override fun checkClientTrusted(c: Array<X509Certificate>, a: String, s: Socket) {}
        override fun checkServerTrusted(c: Array<X509Certificate>, a: String, s: Socket) {}
        override fun checkClientTrusted(c: Array<X509Certificate>, a: String, e: SSLEngine) {}
        override fun checkServerTrusted(c: Array<X509Certificate>, a: String, e: SSLEngine) {}
        override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
    }

    /** A PC without TLS, or the socket under a [TlsPc]. */
    private open class PlainPc(port: Int, from: String) {
        val plain = Socket("127.0.0.1", port, InetAddress.getByName(from), 0).also { it.soTimeout = 5000 }
        open val io: Socket get() = plain
        private val reader by lazy { FrameReader(io.getInputStream()) }
        fun raw(vararg bytes: Int) {
            plain.getOutputStream().write(ByteArray(bytes.size) { bytes[it].toByte() })
            plain.getOutputStream().flush()
        }
        fun send(type: MsgType, payload: ByteArray) {
            io.getOutputStream().write(Protocol.frame(type, payload))
            io.getOutputStream().flush()
        }
        fun auth(json: JSONObject) = send(MsgType.AUTH, json.toString().toByteArray())
        fun read() = reader.read()
        fun close() = try { plain.close() } catch (_: IOException) {}
    }

    private class TlsPc(port: Int, from: String, context: SSLContext, version: String?, cipher: String?) : PlainPc(port, from) {
        val tls = (context.socketFactory.createSocket(plain, "127.0.0.1", port, true) as SSLSocket).also {
            if (version != null) it.enabledProtocols = arrayOf(version)
            if (cipher != null) it.enabledCipherSuites = arrayOf(cipher)
        }
        override val io: Socket get() = tls
    }

    // The key is public on purpose: see test-phone.txt beside it.
    private val keyStore = KeyStore.getInstance("PKCS12").apply {
        load(StreamServerTlsTest::class.java.getResourceAsStream("/test-phone.p12"), PASSWORD)
    }
    private val fingerprint =
        MessageDigest.getInstance("SHA-256").digest(keyStore.getCertificate("phone").encoded)
    private val identity = PhoneIdentity({
        val keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
        keys.init(keyStore, PASSWORD)
        SSLContext.getInstance("TLS").apply { init(keys.keyManagers, null, null) }
    }, fingerprint)

    private val token = ByteArray(32) { (it * 7 + 200).toByte() }
    private val offered = Collections.synchronizedList(mutableListOf<ByteArray>())
    private val logs = Collections.synchronizedList(mutableListOf<String>())
    private val listener = FakeListener()
    private val gate = AuthGate()
    private val firstByte = TestFirstByte()
    private val threadsBefore = Thread.getAllStackTraces().keys
    @Volatile private var allowOld = false
    private var server = newServer()
    private val pcs = mutableListOf<PlainPc>()

    private fun newServer(authTimeoutMs: Long = 5000) = StreamServer(
        port = 0, code = "1234", listener = listener, log = { logs.add(it) }, authTimeoutMs = authTimeoutMs,
        gate = gate, clock = { 0L }, identity = identity, allowOld = { allowOld },
        tokenOk = { offered.add(it); MessageDigest.isEqual(it, token) },
        firstByte = firstByte, newServerSocket = { PeekServerSocket() },
    )

    private fun plainPc(from: String = "127.0.0.1") = PlainPc(server.localPort, from).also { pcs.add(it) }

    private fun tlsPc(
        from: String = "127.0.0.1", version: String? = null, cipher: String? = null, context: SSLContext = clientContext(),
    ) = TlsPc(server.localPort, from, context, version, cipher).also { pcs.add(it) }

    private fun clientContext() = SSLContext.getInstance("TLS").apply { init(null, arrayOf(TrustAll), null) }

    private fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }

    private fun tokenAuth(token: Any) = JSONObject().put("token", token).put("client", "phonecam-pc").put("version", 2)

    private fun codeAuth(code: String) = JSONObject().put("code", code).put("client", "phonecam-pc").put("version", 1)

    private fun pairedPc(from: String = "127.0.0.1", version: String? = null, cipher: String? = null): TlsPc {
        val pc = tlsPc(from, version, cipher)
        pc.auth(tokenAuth(hex(token)))
        assertEquals(MsgType.AUTH_OK, pc.read().first)
        val (type, hello) = pc.read()
        assertEquals(MsgType.HELLO, type)
        assertEquals("test-phone", JSONObject(String(hello)).getString("device"))
        assertNotNull(listener.authed.poll(3, TimeUnit.SECONDS))
        return pc
    }

    private fun assertRefused(pc: PlainPc, reason: String) {
        val (type, payload) = pc.read()
        assertEquals(MsgType.AUTH_FAIL, type)
        assertEquals("{\"reason\":\"$reason\"}", String(payload))
        assertClosed(pc)
    }

    private fun assertClosed(pc: PlainPc) {
        try {
            val got = pc.io.getInputStream().read()
            assertEquals("expected the end of the stream", -1, got)
        } catch (e: SocketTimeoutException) {
            fail("still open")
        } catch (_: IOException) {
        }
    }

    private fun serverThreads() = (Thread.getAllStackTraces().keys - threadsBefore).filter { it.name.startsWith("phonecam-") }

    /** The writer sits in a TLS write that cannot finish: the PC reads nothing and the frame is 8 MB. */
    private fun blockTheWriter() {
        server.sendAudio(0L, ByteArray(Protocol.MAX_PAYLOAD - 8))
        fun writing() = serverThreads().filter { it.name == "phonecam-writer" }
            .any { t -> t.stackTrace.any { "SSLSocket" in it.className } }
        val end = System.nanoTime() + 3_000_000_000
        while (!writing() && System.nanoTime() < end) Thread.sleep(10)
        Thread.sleep(300)
        assertTrue("the writer is not blocked", writing())
    }

    @After fun tearDown() {
        pcs.forEach { it.close() }
        server.stop()
    }

    @Test(timeout = 20000)
    fun tlsClientHelloStartsTls() {
        server.start()
        val pc = pairedPc()
        assertEquals("TLSv1.3", pc.tls.session.protocol)
        val seen = MessageDigest.getInstance("SHA-256").digest(pc.tls.session.peerCertificates[0].encoded)
        assertArrayEquals(identity.fingerprint, seen)
        assertEquals(1, offered.size)
        assertArrayEquals(token, offered[0])

        server.sendVideo(true, 5L, byteArrayOf(1, 2, 3))
        val (type, video) = pc.read()
        assertEquals(MsgType.VIDEO, type)
        assertArrayEquals(byteArrayOf(1, 2, 3), video.copyOfRange(9, video.size))
        pc.send(MsgType.CONTROL, JSONObject().put("cmd", "keyframe").toString().toByteArray())
        assertEquals("keyframe", listener.controls.poll(3, TimeUnit.SECONDS)?.getString("cmd"))
        assertEquals(1, logs.count { "TLSv1.3" in it && pc.tls.session.cipherSuite in it })
        assertTrue("a token in the log", logs.none { hex(token) in it })
    }

    @Test(timeout = 20000)
    fun tls12WithEcdheAndGcmWorks() {
        server.start()
        assertEquals("TLSv1.2", pairedPc(version = "TLSv1.2", cipher = "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256").tls.session.protocol)
    }

    @Test(timeout = 20000)
    fun tls12WithoutEcdheIsRefused() {
        server.start()
        // RSA key exchange. Java's own client no longer offers it, so this ClientHello is made by hand.
        val body = intArrayOf(3, 3) + IntArray(32) { it } + intArrayOf(0, 0, 2, 0x00, 0x9C, 1, 0)
        val hello = plainPc()
        hello.raw(0x16, 3, 1, 0, body.size + 4, 1, 0, 0, body.size, *body)
        val alert = hello.plain.getInputStream().readNBytes(7)
        assertArrayEquals(byteArrayOf(0x15, 3, 3, 0, 2, 2, 40), alert)   // fatal handshake_failure
        hello.close()
        // What the platform's defaults would take: ECDHE with CBC.
        try {
            tlsPc(version = "TLSv1.2", cipher = "TLS_ECDHE_ECDSA_WITH_AES_128_CBC_SHA256").tls.startHandshake()
            fail("CBC was accepted")
        } catch (e: SSLHandshakeException) {
            assertTrue("$e", "handshake_failure" in e.message.orEmpty())   // refused, not just cut off
        }
        assertTrue(offered.isEmpty())
    }

    @Test(timeout = 20000)
    fun aTls12SessionIsNotResumed() {
        server.start()
        val context = clientContext()   // one for both connections: it offers its first session again
        val ids = List(2) {
            val pc = tlsPc(version = "TLSv1.2", context = context)
            pc.auth(tokenAuth(hex(token)))
            assertEquals(MsgType.AUTH_OK, pc.read().first)
            pc.tls.session.let { s -> hex(s.id) + s.creationTime }.also { pc.tls.close(); Thread.sleep(20) }
        }
        assertFalse("resumed", ids[0] == ids[1])
    }

    @Test(timeout = 20000)
    fun oldAuthIsRefusedWithUpdateNeeded() {
        server.start()
        repeat(7) {   // more than the limit for wrong codes
            val pc = plainPc()
            pc.auth(codeAuth(if (it % 2 == 0) "0000" else "1234"))
            assertRefused(pc, "update_needed")
        }
        val garbage = plainPc()
        garbage.send(MsgType.AUTH, byteArrayOf(1, 2, 3))
        assertRefused(garbage, "update_needed")
        assertEquals(0, gate.failures)
        assertNull(listener.failures.poll())
        assertFalse(server.clientConnected)
    }

    @Test(timeout = 20000)
    fun oldAuthWorksWhenAllowed() {
        allowOld = true
        server.start()
        val wrong = plainPc()
        wrong.auth(codeAuth("0000"))
        assertRefused(wrong, "bad_code")
        val pc = plainPc()
        pc.auth(codeAuth("1234"))
        assertEquals(MsgType.AUTH_OK, pc.read().first)
        assertEquals(MsgType.HELLO, pc.read().first)
        assertTrue(offered.isEmpty())
    }

    @Test(timeout = 20000)
    fun otherFirstByteCloses() {
        allowOld = true
        server.start()
        for (b in listOf('G'.code, 0x00, 0x15, 0x01, 0xFF)) {
            val pc = plainPc()
            pc.raw(b)
            assertClosed(pc)
            pc.close()
        }
        val pc = plainPc()   // closed before its first byte
        pc.plain.shutdownOutput()
        assertClosed(pc)
        assertNull(listener.authed.poll())
    }

    @Test(timeout = 20000)
    fun wrongTokenIsNotPaired() {
        server.start()
        val wrong = token.copyOf().also { it[31] = (it[31] + 1).toByte() }
        repeat(7) {   // never a lockout
            val pc = tlsPc()
            pc.auth(tokenAuth(hex(wrong)))
            assertRefused(pc, "not_paired")
        }
        assertEquals(7, offered.size)
        assertEquals(0, gate.failures)
        assertTrue("a token in the log", logs.none { hex(wrong) in it })
        pairedPc()
    }

    @Test(timeout = 20000)
    fun codeInsideTlsIsNeverAccepted() {
        allowOld = true
        server.start()
        val pc = tlsPc()
        pc.auth(codeAuth("1234"))
        assertRefused(pc, "not_paired")
        assertTrue(offered.isEmpty())
        assertEquals(0, gate.failures)
        assertFalse(server.clientConnected)
    }

    @Test(timeout = 20000)
    fun malformedTokensAreNotEvenCompared() {
        server.start()
        val good = hex(token)
        val bad = listOf(tokenAuth(""), tokenAuth(good.dropLast(2)), tokenAuth(good + "00"), tokenAuth("+1" + good.drop(2)),
            tokenAuth(good.uppercase()), tokenAuth(5), tokenAuth(JSONObject()))
        for (json in bad) {
            val pc = tlsPc()
            pc.auth(json)
            assertRefused(pc, "not_paired")
        }
        val pc = tlsPc()
        pc.send(MsgType.AUTH, byteArrayOf(1, 2, 3))
        assertRefused(pc, "not_paired")
        assertTrue(offered.isEmpty())
    }

    @Test(timeout = 20000)
    fun slowHandshakeEndsAtTheAuthTimeout() {
        server = newServer(authTimeoutMs = 700)
        server.start()
        val halfHello = plainPc()
        val start = System.nanoTime()
        halfHello.raw(0x16, 0x03, 0x01, 0x02, 0x00, 0x01)   // a 512-byte record that never comes
        assertClosed(halfHello)
        val ms = (System.nanoTime() - start) / 1_000_000
        assertTrue("closed after $ms ms", ms in 400..2500)
    }

    @Test(timeout = 20000)
    fun silentClientsEndAtTheAuthTimeout() {
        server = newServer(authTimeoutMs = 700)
        server.start()
        assertClosed(plainPc())
        val shaken = tlsPc()   // finishes the handshake, then says nothing
        shaken.tls.startHandshake()
        assertClosed(shaken)
        assertNull(listener.authed.poll())
        // Every socket was closed before its descriptor was let go.
        repeat(2) { assertEquals(true, firstByte.released.poll(3, TimeUnit.SECONDS)) }
    }

    @Test(timeout = 20000)
    fun tlsConnectionsCountForTheLimits() {
        server.start()
        val waiting = List(2) { tlsPc().also { it.tls.startHandshake() } }   // 2 for each address
        assertClosed(plainPc())
        for (i in 2..8) repeat(2) { tlsPc(from = "127.0.0.$i").tls.startHandshake() }   // 16 in all
        assertClosed(plainPc(from = "127.0.0.9"))
        waiting[0].auth(tokenAuth(hex(token)))   // a paired PC gives its place back
        assertEquals(MsgType.AUTH_OK, waiting[0].read().first)
        tlsPc().tls.startHandshake()
    }

    @Test(timeout = 20000)
    fun secondTlsClientReplacesTheFirst() {
        server.start()
        val first = pairedPc()
        val second = pairedPc()
        assertClosed(first)
        server.sendAudio(1L, ByteArray(4))
        assertEquals(MsgType.AUDIO, second.read().first)
        assertTrue(server.clientConnected)
        assertNull(listener.gone.poll(200, TimeUnit.MILLISECONDS))
        second.close()
        assertNotNull(listener.gone.poll(3, TimeUnit.SECONDS))
    }

    @Test(timeout = 20000)
    fun clientWithABlockedWriteIsReplacedAtOnce() {
        server.start()
        pairedPc()
        blockTheWriter()
        val start = System.nanoTime()
        pairedPc()
        val ms = (System.nanoTime() - start) / 1_000_000
        assertTrue("took $ms ms", ms < 2000)
    }

    @Test(timeout = 20000)
    fun stopReturnsWithin2sDuringTlsWrite() {
        server.start()
        pairedPc()
        blockTheWriter()
        val start = System.nanoTime()
        server.stop()
        val ms = (System.nanoTime() - start) / 1_000_000
        assertTrue("stop took $ms ms", ms < 2000)
        assertNoServerThreads()
    }

    @Test(timeout = 20000)
    fun noServerThreadIsLeftAfterStop() {
        server.start()
        pairedPc()
        plainPc().raw(0x16, 0x03, 0x01)                  // in the handshake
        tlsPc(from = "127.0.0.2").tls.startHandshake()   // before AUTH
        plainPc(from = "127.0.0.3")                      // before the first byte
        Thread.sleep(200)
        assertTrue(serverThreads().size >= 6)
        server.stop()
        assertNoServerThreads()
        assertNull(listener.gone.poll())
    }

    @Test(timeout = 60000)
    fun stopDuringHandshakesLeavesNothing() {
        repeat(20) { round ->
            server = newServer()
            server.start()
            val pcs = List(2) { i -> tlsPc(from = "127.0.0.${i + 1}") }
            val shaking = pcs.map { pc -> Thread { try { pc.auth(tokenAuth(hex(token))) } catch (_: IOException) {} }.also { it.start() } }
            Thread.sleep(round.toLong())
            server.stop()
            assertNoServerThreads()
            assertFalse(server.clientConnected)
            shaking.forEach { it.join(3000) }
        }
    }

    private fun assertNoServerThreads() {
        val end = System.nanoTime() + 300_000_000   // a joined thread may still be in the list for a moment
        while (serverThreads().isNotEmpty() && System.nanoTime() < end) Thread.sleep(10)
        assertEquals(emptyList<String>(), serverThreads().map { it.name })
    }

    private companion object {
        val PASSWORD = "pixe11-test".toCharArray()
    }
}
