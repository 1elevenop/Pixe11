package dev.phonecam.net

import org.json.JSONObject
import java.io.IOException
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLSocket

interface ServerListener {
    /** A client passed auth and is now the current client. Runs on that client's reader thread. */
    fun onClientAuthed()

    /** The service should produce a keyframe soon (fresh client, or the send queue dropped video). */
    fun onKeyframeNeeded()

    /** A CONTROL message arrived from the current client (reader thread). */
    fun onControl(msg: JSONObject)

    /**
     * The current client disconnected. Not called when a client is replaced by a newly authed one
     * (the new [onClientAuthed] follows instead), and not called after [StreamServer.stop].
     */
    fun onClientGone()

    /** HELLO capabilities, sent to every newly authed client. May be called on any server thread. */
    fun helloJson(): JSONObject

    /**
     * The count of wrong codes from all addresses since the last successful pairing changed
     * ([wrongCode]: a wrong code was just given; false: a success reset it to 0). [sharedUsed] is the
     * used part of the shared limit ([AuthGate.sharedUsed]); only a wrong code changes it. For
     * persisting and the phone UI.
     * Any server thread, but called under the auth lock, so calls arrive in the order they happened
     * (a newer count is never overwritten by an older one). The client gets its answer after this
     * returns: save a wrong code before that. Must not call back into the server.
     */
    fun onAuthFailures(failures: Int, sharedUsed: Int, wrongCode: Boolean) {}

    /**
     * Too many wrong codes ([AuthGate]): return a new pairing code, already persisted and shown
     * on the phone, or null to keep the current one. Any server thread, under the auth lock: no code
     * is checked until this returns. Must not call back into the server.
     */
    fun newPairingCode(): String? = null
}

/**
 * Single-client TCP server for the PhoneCam protocol.
 *
 * Threads: one accept thread; per connection one reader thread (AUTH, then CONTROL loop) and, once
 * authed, one writer thread draining that client's [SendQueue]. A timer thread closes connections
 * that fail to authenticate within [authTimeoutMs]. Only [current] is guarded by [lock]; sockets
 * and queues are individually thread-safe. Listener callbacks are never invoked under [lock].
 *
 * With an [identity] the first byte picks the protocol: TLS (the same frames inside, AUTH with a token that
 * [tokenOk] knows), or the old unencrypted one with the pairing code, only while [allowOld]. Without an
 * identity (this phone could not make a key) there is only the old one.
 *
 * Closing: always the plain socket first, then the TLS one over it. SSLSocket.close() waits for a blocked
 * write, which only the plain socket's close ends. [sockets] and the auth timer know the plain ones only; the
 * connection's own thread then closes the TLS one.
 *
 * Keep-alive: none. The PC treats >3 s of read idle as a dropped connection, so the service must
 * send STATUS once per second (and audio) while a client is connected.
 */
class StreamServer(
    private val port: Int = 4747,
    code: String,
    private val listener: ServerListener,
    private val log: (String) -> Unit = {},
    private val authTimeoutMs: Long = 5000,
    private val gate: AuthGate = AuthGate(),
    private val maxPreAuth: Int = 16,
    private val maxPreAuthPerAddress: Int = 2,
    private val maxAuthPayload: Int = 1024,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    /** Set it before [start]. */
    @Volatile var identity: PhoneIdentity? = null,
    private val allowOld: () -> Boolean = { false },
    private val tokenOk: (ByteArray) -> Boolean = { false },
    private val firstByte: FirstByte = SocketFirstByte(),
    private val newServerSocket: () -> ServerSocket = { ServerSocket() },
) {
    /** [io] carries the frames: [socket] itself, or the TLS socket over it. */
    private class Client(private val socket: Socket, val io: Socket, val queue: SendQueue) {
        @Volatile private var closed = false
        fun close() {
            if (closed) return
            closed = true
            queue.close()
            try { socket.close() } catch (_: IOException) {}   // first: see StreamServer
            if (io !== socket) try { io.close() } catch (_: IOException) {}
        }
    }

    private val lock = Any()
    private var current: Client? = null          // guarded by lock
    private var cachedConfig: ByteArray? = null  // framed CONFIG; guarded by lock
    @Volatile private var codecConfig: ByteArray? = null

    @Volatile private var serverSocket: ServerSocket? = null
    @Volatile private var stopped = true
    private var acceptThread: Thread? = null
    private var timer: ScheduledExecutorService? = null
    private val sockets = ConcurrentHashMap.newKeySet<Socket>()
    private val threads = ConcurrentHashMap.newKeySet<Thread>()
    private val preAuth = HashMap<String, Int>()   // connections not authed yet, by address; guarded by itself

    // One pairing attempt at a time: the wait, the comparison and the count are one step (see AuthGate).
    private val authLock = Any()

    /** The pairing code in force; replaced when [gate] asks for a rotation. */
    @Volatile var code: String = code
        private set

    val clientConnected: Boolean get() = synchronized(lock) { current != null }

    /** Actual bound port (useful when constructed with port 0), or -1 if not started. */
    val localPort: Int get() = serverSocket?.localPort ?: -1

    @Synchronized
    fun start() {
        if (!stopped) return
        val ss = newServerSocket()
        ss.reuseAddress = true
        ss.bind(InetSocketAddress(port))   // all interfaces
        serverSocket = ss
        stopped = false
        timer = Executors.newSingleThreadScheduledExecutor { r ->
            Thread(r, "phonecam-auth-timer").also { it.isDaemon = true }
        }
        acceptThread = Thread({ acceptLoop(ss) }, "phonecam-accept").also {
            it.isDaemon = true
            it.start()
        }
        log("listening on ${ss.localPort}")
    }

    /** Closes the listener and every connection, then joins all server threads. Idempotent. */
    @Synchronized
    fun stop() {
        if (stopped) return
        stopped = true
        try { serverSocket?.close() } catch (_: IOException) {}
        timer?.shutdownNow()
        val old: Client?
        synchronized(lock) {
            old = current
            current = null
        }
        old?.close()
        sockets.forEach { try { it.close() } catch (_: IOException) {} }
        acceptThread?.join(2000)
        // Twice: a client that passed AUTH just now may have started its writer after the first look.
        repeat(2) { threads.toTypedArray().forEach { it.join(2000) } }
        acceptThread = null
        timer = null
        serverSocket = null
        log("stopped")
    }

    /** Caches SPS/PPS (MediaCodec BUFFER_FLAG_CODEC_CONFIG output) to prepend to keyframes. */
    fun setCodecConfig(csd: ByteArray) {
        codecConfig = csd.copyOf()
    }

    /** Caches the CONFIG JSON: sent after HELLO to new clients, broadcast to the current client. */
    fun setConfig(cfg: JSONObject) {
        val framed = Protocol.json(MsgType.CONFIG, cfg)
        val c: Client?
        synchronized(lock) {
            cachedConfig = framed
            c = current
        }
        c?.queue?.offerOther(framed)
    }

    fun sendVideo(keyframe: Boolean, ptsUs: Long, data: ByteArray) {
        val c = synchronized(lock) { current } ?: return
        val csd = codecConfig
        val body = if (keyframe && csd != null && !data.startsWith(csd)) csd + data else data
        c.queue.offerVideo(keyframe, Protocol.frame(MsgType.VIDEO, Protocol.video(keyframe, ptsUs, body)))
    }

    fun sendAudio(ptsUs: Long, pcm: ByteArray) {
        val c = synchronized(lock) { current } ?: return
        c.queue.offerOther(Protocol.frame(MsgType.AUDIO, Protocol.audio(ptsUs, pcm)))
    }

    fun sendJson(type: MsgType, obj: JSONObject) {
        val c = synchronized(lock) { current } ?: return
        c.queue.offerOther(Protocol.json(type, obj))
    }

    private fun ByteArray.startsWith(prefix: ByteArray): Boolean {
        if (size < prefix.size) return false
        for (i in prefix.indices) if (this[i] != prefix[i]) return false
        return true
    }

    private fun acceptLoop(ss: ServerSocket) {
        while (!stopped) {
            val s = try {
                ss.accept()
            } catch (e: IOException) {
                if (!stopped) log("accept failed: $e")
                return
            }
            if (stopped) {
                try { s.close() } catch (_: IOException) {}
                return
            }
            val address = addressKey(s.inetAddress)
            if (!takePreAuth(address)) {
                log("too many unauthenticated connections, refusing")
                try { s.close() } catch (_: IOException) {}
                continue
            }
            sockets.add(s)
            val t = Thread({ handle(s, address) }, "phonecam-client")
            t.isDaemon = true
            threads.add(t)
            t.start()
        }
    }

    /** Counts a new connection from [address]; false when it, or all addresses together, have too many. */
    private fun takePreAuth(address: String): Boolean = synchronized(preAuth) {
        val mine = preAuth[address] ?: 0
        val free = mine < maxPreAuthPerAddress && preAuth.values.sum() < maxPreAuth
        if (free) preAuth[address] = mine + 1
        free
    }

    private fun givePreAuthBack(address: String): Unit = synchronized(preAuth) {
        val left = (preAuth[address] ?: 0) - 1
        if (left > 0) preAuth[address] = left else preAuth.remove(address)
    }

    /** Serves one connection from [address] (an [addressKey]) until it ends. */
    private fun handle(socket: Socket, address: String) {
        var client: Client? = null
        var tls: SSLSocket? = null
        var preAuthHeld = true
        fun releasePreAuth() { if (preAuthHeld) { preAuthHeld = false; givePreAuthBack(address) } }
        try {
            socket.tcpNoDelay = true
            socket.sendBufferSize = 1 shl 20
            val deadline = timer?.schedule({ closeQuietly(socket) }, authTimeoutMs, TimeUnit.MILLISECONDS)
            val id = identity
            var old = true
            if (id != null) when (val first = firstByte.peek(socket)) {
                TLS_HANDSHAKE -> {
                    old = false
                    tls = id.wrap(socket)
                    tls.startHandshake()
                    log("${tls.session.protocol} ${tls.session.cipherSuite}")
                }
                OLD_AUTH -> {}
                else -> {
                    log("first byte was $first, closing")
                    return
                }
            }
            val io: Socket = tls ?: socket
            val input = io.getInputStream()

            // Pre-auth frames are capped (rejected before allocation); full-size reader afterwards.
            val (type, payload) = FrameReader(input, maxAuthPayload).read()
            if (type != MsgType.AUTH) {
                log("first message was $type, closing")
                return
            }
            val verdict = when {
                !old -> checkToken(payload)
                id == null || allowOld() -> checkAuth(payload, address)
                else -> JSONObject().put("reason", "update_needed")   // whatever the code: not a wrong one
            }
            if (verdict != null) {
                releasePreAuth()   // before the answer: the client may connect again as soon as it reads it
                log("auth refused: $verdict")
                io.getOutputStream().write(Protocol.json(MsgType.AUTH_FAIL, verdict))
                io.getOutputStream().flush()
                socket.shutdownOutput()   // the plain one: older SSLSockets do not support it
                return
            }
            if (deadline != null && !deadline.cancel(false)) return  // timed out concurrently

            client = register(socket, io)
            releasePreAuth()
            startWriter(client)
            val reader = FrameReader(input)
            log("client authed")
            listener.onClientAuthed()
            listener.onKeyframeNeeded()

            while (true) {
                val (t, p) = reader.read()
                if (t == MsgType.CONTROL) {
                    val msg = try { JSONObject(String(p, Charsets.UTF_8)) } catch (e: Exception) {
                        log("bad CONTROL json: $e")
                        continue
                    }
                    listener.onControl(msg)
                }
            }
        } catch (e: Exception) {
            // EOF, reset, close from stop()/replacement/timeout, or ProtocolException.
            if (!stopped) log("connection ended: $e")
        } finally {
            releasePreAuth()
            val wasCurrent = client?.let { release(it) } ?: false
            closeQuietly(socket)
            tls?.let { closeQuietly(it) }
            firstByte.release(socket)
            sockets.remove(socket)
            threads.remove(Thread.currentThread())
            if (wasCurrent) notifyGone()
        }
    }

    /** Detaches and closes [c]. True if it was the current client (caller then reports gone). */
    private fun release(c: Client): Boolean {
        var wasCurrent = false
        synchronized(lock) {
            if (current === c) {
                current = null
                wasCurrent = true
            }
        }
        c.close()
        return wasCurrent
    }

    private fun notifyGone() {
        if (stopped) return
        try { listener.onClientGone() } catch (e: Exception) { log("onClientGone threw: $e") }
    }

    private fun register(socket: Socket, io: Socket): Client {
        val queue = SendQueue(clock = clock)
        queue.onNeedKeyframe = { listener.onKeyframeNeeded() }
        queue.waitForKeyframe()   // a new client must start on a keyframe
        val hello = Protocol.json(MsgType.HELLO, listener.helloJson())
        val client = Client(socket, io, queue)
        // Writer stalled for too long (peer vanished): drop the client and report it gone.
        queue.onDead = {
            log("send queue stalled, dropping client")
            if (release(client)) notifyGone()
        }
        val old: Client?
        synchronized(lock) {
            queue.offerOther(Protocol.frame(MsgType.AUTH_OK, ByteArray(0)))
            queue.offerOther(hello)
            cachedConfig?.let { queue.offerOther(it) }
            old = current
            current = client
        }
        old?.close()   // replaced client: its reader sees an error and exits without onClientGone
        return client
    }

    private fun startWriter(client: Client) {
        val t = Thread({
            try {
                val out = client.io.getOutputStream()
                while (true) {
                    val frame = client.queue.take() ?: break
                    out.write(frame)
                }
            } catch (e: Exception) {
                if (!stopped) log("writer ended: $e")
            } finally {
                client.close()   // unblocks the reader if the write side failed
                threads.remove(Thread.currentThread())
            }
        }, "phonecam-writer")
        t.isDaemon = true
        threads.add(t)
        t.start()
    }

    /**
     * Null when the code is right; otherwise the AUTH_FAIL payload: `{"reason":"bad_code"}`, or
     * `{"reason":"rate_limited","retry_after_s":n}` during a lockout (the code is not even checked
     * then, and the attempt does not count). [gate] decides, for this [address] (an [addressKey]).
     */
    private fun checkAuth(payload: ByteArray, address: String): JSONObject? {
        val failures: Int
        synchronized(authLock) {   // also orders the listener calls
            val now = clock()
            val wait = gate.lockoutRemaining(address, now)
            if (wait > 0) {
                val seconds = ((wait + 999) / 1000).coerceAtMost(MAX_RETRY_AFTER_S)
                return JSONObject().put("reason", "rate_limited").put("retry_after_s", seconds)
            }
            val rotate: Boolean
            if (codeMatches(payload)) {
                val had = gate.failures
                gate.succeeded(address)
                if (had == 0) return null
                failures = 0
                rotate = false
            } else {
                rotate = gate.failed(address, now)
                failures = gate.failures
            }
            try { listener.onAuthFailures(failures, gate.sharedUsed, wrongCode = failures > 0) } catch (e: Exception) { log("onAuthFailures threw: $e") }
            if (rotate) {   // still under the lock: the next attempt is compared with the new code
                val next = try { listener.newPairingCode() } catch (e: Exception) { log("newPairingCode threw: $e"); null }
                if (next != null) {
                    code = next
                    log("pairing code rotated after $failures failed attempts")
                }
            }
        }
        return if (failures == 0) null else JSONObject().put("reason", "bad_code")
    }

    /**
     * AUTH inside TLS: null when [tokenOk] knows the token, else the AUTH_FAIL payload. A code is never
     * accepted here: a device in the middle could pass it on. A token cannot be guessed, so no count.
     */
    private fun checkToken(payload: ByteArray): JSONObject? {
        val hex = try {
            JSONObject(String(payload, Charsets.UTF_8)).opt("token") as? String
        } catch (e: Exception) {
            null
        }
        val known = hex != null && TOKEN.matches(hex) &&
            tokenOk(hex.chunked(2).map { it.toInt(16).toByte() }.toByteArray())
        return if (known) null else JSONObject().put("reason", "not_paired")
    }

    private fun codeMatches(payload: ByteArray): Boolean = try {
        val given = JSONObject(String(payload, Charsets.UTF_8)).optString("code", "")
        MessageDigest.isEqual(given.toByteArray(Charsets.UTF_8), code.toByteArray(Charsets.UTF_8))
    } catch (e: Exception) {
        false
    }

    private fun closeQuietly(s: Socket) {
        try { s.close() } catch (_: IOException) {}
    }

    private companion object {
        /** The largest `retry_after_s` of the protocol. A longer wait is reported again at the next try. */
        const val MAX_RETRY_AFTER_S = 3600L

        /** The first byte of a TLS connection (a handshake record), and of an old one (an AUTH frame). */
        const val TLS_HANDSHAKE = 0x16
        val OLD_AUTH = MsgType.AUTH.id

        /** 256 bits as lowercase hex. */
        val TOKEN = Regex("[0-9a-f]{64}")
    }
}
