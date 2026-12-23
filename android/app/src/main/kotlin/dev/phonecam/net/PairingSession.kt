package dev.phonecam.net

import org.json.JSONObject
import java.io.IOException
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/**
 * The pairing window ("Pair a PC" on the phone) and the conversation with the one PC that pairs in it.
 *
 * The screen calls [open], [close], [scanned] and [confirmDigits]; none of them waits for the network. The
 * server calls [start] for each PC that wants to pair, then uses the [Attempt] with two threads: one gives it
 * what the PC sent, one sends what it wants to say.
 *
 * The window closes after [WINDOW_MS], after [MAX_FAILURES] failed attempts, and after one PC was paired.
 * A failed attempt before that leaves it open: [state] is Failed and [isOpen] still true.
 *
 * Thread-safe. [onState] is called outside the lock, in order, on whichever thread made the change.
 * Secrets, digits and tokens never go to [log].
 */
class PairingSession(
    val pcs: PairedPcs,
    private val phoneName: () -> String,
    /** Milliseconds that also run while the phone sleeps. */
    private val clock: () -> Long,
    private val log: (String) -> Unit = {},
) {
    sealed interface State {
        data object Closed : State
        data object Waiting : State

        /** Show both; the user compares [text] (6 digits) with the PC. */
        data class Digits(val text: String, val pcName: String) : State {
            override fun toString() = "Digits"   // never in a log
        }

        data class Done(val pcName: String) : State

        /** [reason]: one of the constants of [PairingSession]. */
        data class Failed(val reason: String) : State
    }

    /** What the server does with a PC that wants to pair. */
    internal sealed interface Start
    internal class Refused(val reason: String) : Start

    /** What the sending thread does next. */
    internal sealed interface Step
    internal class Say(val json: JSONObject) : Step

    /** Send it, then the conversation is over. */
    internal class SayFail(val json: JSONObject) : Step

    /** Call [Attempt.finish]. */
    internal object Finish : Step

    /** Gets each new state. Set it, then read [state] once. */
    @Volatile var onState: (State) -> Unit = {}

    private val random = SecureRandom()
    private val lock = ReentrantLock()
    private val changed = lock.newCondition()

    // All guarded by lock.
    private var window = 0            // counts the windows, so an old watcher ends
    private var opened = false
    private var openedAt = 0L
    private var failures = 0
    private var secret: ByteArray? = null          // scanned, no proof was right for it yet
    private var scannedAt = 0L
    private val spent = mutableListOf<ByteArray>()   // secrets that paired a PC
    private var attempt: Attempt? = null
    private var first: First? = null               // paired, but it has not come back with its token yet
    private var now: State = State.Closed
    private val news = ArrayDeque<State>()
    private var telling = false

    val state: State get() = change { now }

    /** PCs are let in. Can be true while [state] is Failed: the next attempt may work. */
    val isOpen: Boolean get() = change { opened }

    /** The user opened "Pair a PC". While it is open already: only takes a failure off the screen. */
    fun open(): Unit = change {
        if (opened) {
            if (attempt == null) show(State.Waiting)
            return@change
        }
        // An attempt here is sending the token of the last window; it ends by itself, new PCs get "busy".
        opened = true
        openedAt = clock()
        failures = 0
        secret = null
        val mine = ++window
        show(State.Waiting)
        Thread({ watch(mine) }, "phonecam-pair-window").apply { isDaemon = true }.start()
    }

    /** The user left or cancelled. Nothing is saved, unless the token is on its way at this moment. */
    fun close(): Unit = change {
        shut()
        val a = attempt
        if (a != null && a.sending) return@change   // too late: it ends as Done or Failed
        a?.drop(CANCELLED)
        show(State.Closed)
    }

    /**
     * The secret of a scanned QR code. A repeat changes nothing; another one replaces it only while no proof
     * was checked. False: not taken (window closed, or a code that already paired a PC).
     */
    fun scanned(secret: ByteArray): Boolean = change {
        if (!opened || secret.size != SECRET_BYTES || spent.any { MessageDigest.isEqual(it, secret) }) return@change false
        val checked = attempt?.checked
        if (checked != null) return@change MessageDigest.isEqual(checked, secret)
        if (this.secret?.let { MessageDigest.isEqual(it, secret) } != true) scannedAt = clock()
        this.secret = secret.copyOf()
        attempt?.checkProof()
        true
    }

    /**
     * The user says that the digits are the same. Give the [shown] text: then a tap does not count for another
     * PC whose digits replaced them at that moment.
     */
    fun confirmDigits(shown: String? = null): Unit = change {
        val s = now
        if (s is State.Digits && (shown == null || shown == s.text)) attempt?.confirmed()
    }

    /** The paired PC [id] came with its token, so it has saved the pairing. */
    internal fun connected(id: String) {
        pcs.confirm(id)
        change {
            val f = first?.takeIf { it.id == id } ?: return@change
            first = null
            f.came = true
            if (!opened) show(State.Done(f.pcName))
        }
    }

    /**
     * A PC sent its first PAIR message. [f]: this phone's fingerprint. It takes the place of a PC that only waits
     * for its QR code to be scanned: that one asks again, and may be a PC that nobody is looking at.
     */
    internal fun start(payload: ByteArray, f: ByteArray): Start {
        val name = phoneName()
        val full = pcs.full
        return change {
            if (!opened) return@change Refused(CLOSED)
            if (attempt?.waitsForScan == false) return@change Refused(BUSY)
            val msg = parse(payload)
            val pcName = msg?.opt("name") as? String
            val how = msg?.opt("how")
            val np = hexBytes(msg?.opt("np"), NONCE_BYTES)
            if (msg?.opt("step") != "start" || pcName == null || !(how == "digits" || how == "qr" && np != null)) {
                log("a bad start of a pairing")
                return@change Refused(WRONG)   // not counted: nobody has seen anything of it
            }
            if (full) {
                show(State.Failed(FULL))
                return@change Refused(FULL)
            }
            attempt?.drop(BUSY)
            Attempt(PairedPcs.cleanName(pcName), name, f, if (how == "qr") np else null).also {
                attempt = it
                show(State.Waiting)
                it.begin()
            }
        }
    }

    private enum class Phase { TALKING, SAVING, SENDING, PAIRED, FAILED }

    /** The conversation with one PC. Everything is guarded by the session's lock. */
    internal inner class Attempt(
        private val pcName: String, private val phone: String, private val f: ByteArray, private var np: ByteArray?,
    ) : Start {
        private val qr = np != null
        private val nh = ByteArray(NONCE_BYTES).also(random::nextBytes)
        private val out = ArrayDeque<Step>()
        private var phase = Phase.TALKING
        private var expected: String? = null   // the PC's next step
        private var proof: ByteArray? = null
        private var pcReady = false
        private var userReady = false
        private var lost = false               // the PC went away while the token was being sent
        /** The secret that the PC's proof was right for. */
        var checked: ByteArray? = null
            private set

        val sending: Boolean get() = phase == Phase.SENDING

        /** By QR, and no scanned code has fitted it. Many can come and go; none of them is a failure. */
        val waitsForScan: Boolean get() = qr && checked == null
        val paired: Boolean get() = lock.withLock { phase == Phase.PAIRED }
        val failed: Boolean get() = lock.withLock { phase == Phase.FAILED }

        fun begin() {
            if (qr) {
                say(nonce())
                expected = "proof"
            } else {
                say(step("commit").put("commit", PairingProof.commit(nh).toHex()))
                expected = "nonce"
            }
        }

        /** A PAIR message from the PC. Never waits. */
        fun receive(payload: ByteArray): Unit = change {
            if (phase == Phase.PAIRED || phase == Phase.FAILED) return@change
            val msg = parse(payload)
            val step = msg?.opt("step")
            if (step == "fail") {
                val reason = msg.opt("reason") as? String
                end(if (reason in REASONS) reason!! else CANCELLED, tellPc = false)
                return@change
            }
            if (step == null || step != expected) return@change end(WRONG)
            expected = null
            when (step) {
                "proof" -> {
                    proof = hexBytes(msg.opt("mac"), MAC_BYTES) ?: return@change end(WRONG)
                    checkProof()
                }
                "nonce" -> {
                    val theirs = hexBytes(msg.opt("np"), NONCE_BYTES) ?: return@change end(WRONG)
                    np = theirs
                    say(nonce())
                    expected = "ok"
                    show(State.Digits(PairingProof.digits(f, theirs, nh), pcName))
                }
                "ok" -> {
                    pcReady = true
                    finishIfReady()
                }
            }
        }

        /** The connection ended. */
        fun gone(): Unit = change { end(LOST, tellPc = false) }

        /** Waits for the next thing to do; null when there is nothing more to say. */
        fun next(): Step? = lock.withLock {
            while (out.isEmpty() && phase == Phase.TALKING) changed.await()
            out.removeFirstOrNull()
        }

        /**
         * Saves the PC and sends the token with [send]. Null: failed, and nothing is saved; [next] then says
         * what the PC gets. The disk and the network are used outside the lock.
         */
        fun finish(send: (JSONObject) -> Unit): PairedPc? {
            val token = try {
                pcs.add(pcName, pending = true)
            } catch (e: TooManyPcsException) {
                change { end(FULL) }
                return null
            } catch (e: IOException) {
                log("pairing failed: $e")
                change { end(NOT_SAVED, wire = CANCELLED) }
                return null
            }
            val pc = pcs.find(token)
            val go = change {
                if (pc == null) end(CANCELLED)   // removed in the list at this moment
                (phase == Phase.SAVING).also { if (it) phase = Phase.SENDING }
            }
            if (pc == null) return null
            val sent = go && try {
                send(step("token").put("token", token.toHex()))
                true
            } catch (e: Exception) {
                log("sending the token failed: ${e.javaClass.simpleName}")
                false
            }
            val done = change {
                if (!sent || lost) return@change false
                phase = Phase.PAIRED
                attempt = null
                checked?.let { spent.add(it) }
                shut()
                true
            }
            if (done) {
                // The network can take the token without the PC ever getting it. So "paired" is said, and the PC is
                // listed, only when it comes back with the token.
                awaitFirst(First(pc.id, pcName))
                return pc
            }
            pcs.remove(pc.id)
            change { if (phase == Phase.SENDING) fail(LOST, tellPc = false) }
            return null
        }

        fun confirmed() {
            userReady = true
            finishIfReady()
        }

        fun checkProof() {
            val mac = proof ?: return
            val s = secret ?: return
            // Another PC's code, or somebody in the middle. The scanned secret stays for the next PC: nobody can
            // guess it. When none comes in time, expire() says so.
            if (!MessageDigest.isEqual(PairingProof.proof(s, "pc", f, np!!, nh), mac)) {
                log("a PC whose code was not the scanned one")
                return drop(BUSY)
            }
            secret = null
            checked = s
            proof = null
            say(step("proof").put("mac", PairingProof.proof(s, "phone", f, np!!, nh).toHex()))
            expected = "ok"
        }

        private fun finishIfReady() {
            if (phase != Phase.TALKING || !pcReady || !(qr || userReady)) return
            phase = Phase.SAVING
            out.add(Finish)
            changed.signalAll()
        }

        /** Ends it, whatever it is doing. While the token is being sent, [finish] decides after that. */
        private fun end(reason: String, tellPc: Boolean = true, wire: String = reason) {
            if (phase == Phase.SENDING) lost = true
            else if (phase == Phase.TALKING && waitsForScan) drop(if (tellPc) wire else null)
            else if (phase != Phase.FAILED && phase != Phase.PAIRED) fail(reason, tellPc, wire)
        }

        fun fail(reason: String, tellPc: Boolean = true, wire: String = reason) {
            drop(if (tellPc) wire else null)
            failed(reason)
        }

        /** Ends it without counting a failure; the PC gets [wire]. */
        fun drop(wire: String?) {
            phase = Phase.FAILED
            out.clear()
            if (wire != null) out.add(SayFail(failMessage(wire)))
            changed.signalAll()
            attempt = null
        }

        private fun nonce() = step("nonce").put("nh", nh.toHex()).put("name", phone)

        private fun say(json: JSONObject) {
            out.add(Say(json))
            changed.signalAll()
        }
    }

    // The rest runs under the lock, except tell() and watch().

    private fun failed(reason: String) {
        log("pairing failed: $reason")
        if (opened && ++failures >= MAX_FAILURES) shut()
        show(State.Failed(reason))
    }

    private fun shut() {
        opened = false
        secret = null
        changed.signalAll()
    }

    private fun expire() {
        if (opened && secret != null && clock() - scannedAt >= SCAN_MS && attempt?.checked == null) {
            secret = null
            log("no PC with the scanned code")
            show(State.Failed(NO_PC))
        }
        if (!opened || clock() - openedAt < WINDOW_MS) return
        val a = attempt
        shut()
        if (a != null && a.sending) return
        if (a != null) a.fail(TIMEOUT) else show(State.Failed(TIMEOUT))
    }

    private fun show(next: State) {
        if (next == now) return
        now = next
        news.add(next)
    }

    /** Runs [block] under the lock, after closing a window whose time is over, then tells [onState]. */
    private fun <T> change(block: () -> T): T {
        val result = lock.withLock {
            expire()
            block()
        }
        tell()
        return result
    }

    /** One thread at a time tells, so the order stays; a change made meanwhile is told by that thread. */
    private fun tell() {
        if (lock.isHeldByCurrentThread) return
        while (true) {
            val next = lock.withLock {
                if (telling) return
                (news.removeFirstOrNull() ?: return).also { telling = true }
            }
            try { onState(next) } catch (e: Exception) { log("onState threw: $e") }
            lock.withLock { telling = false }
        }
    }

    private class First(val id: String, val pcName: String) { var came = false }

    /** Waits [FIRST_MS] for the PC to come with its token, else drops it. */
    private fun awaitFirst(mine: First) {
        val since = clock()
        change { first = mine }
        Thread({
            while (change {
                    if (!mine.came && clock() - since < FIRST_MS) changed.await(WATCH_STEP_MS, TimeUnit.MILLISECONDS)
                    !mine.came && clock() - since < FIRST_MS
                }) { /* wait on */ }
            if (pcs.dropPending(mine.id)) {
                log("the PC did not come back with its token")
                change {
                    if (first !== mine) return@change
                    first = null
                    if (!opened && now != State.Closed) show(State.Failed(LOST))
                }
            }
        }, "pixe11-first-connect").apply { isDaemon = true }.start()
    }

    /** Closes window [mine] in time also when nobody calls. In steps, as [clock] may run on while this sleeps. */
    private fun watch(mine: Int) {
        while (true) {
            val more = change {
                if (opened && window == mine) changed.await(WATCH_STEP_MS, TimeUnit.MILLISECONDS)
                opened && window == mine
            }
            if (!more) return
        }
    }

    companion object {
        const val WINDOW_MS = 120_000L
        const val MAX_FAILURES = 5

        /** How long a scanned code waits for its PC, which asks every second. */
        const val SCAN_MS = 10_000L

        /** How long a paired PC may take to connect with its token. It does so at once. */
        const val FIRST_MS = 10_000L

        // Reasons that also go over the network.
        const val CLOSED = "closed"
        const val BUSY = "busy"
        const val WRONG = "wrong"
        const val CANCELLED = "cancelled"
        const val TIMEOUT = "timeout"
        const val FULL = "full"

        // Only for the phone's screen.
        /** The connection to the PC ended. */
        const val LOST = "lost"
        /** The phone's storage failed. */
        const val NOT_SAVED = "not_saved"
        /** No PC has the scanned code. */
        const val NO_PC = "no_pc"

        private val REASONS = setOf(CLOSED, BUSY, WRONG, CANCELLED, TIMEOUT, FULL)
        private const val SECRET_BYTES = 16
        private const val NONCE_BYTES = 32
        private const val MAC_BYTES = 32
        private const val WATCH_STEP_MS = 250L

        internal fun failMessage(reason: String): JSONObject = step("fail").put("reason", reason)

        private fun step(name: String) = JSONObject().put("step", name)

        private fun parse(payload: ByteArray): JSONObject? = try {
            JSONObject(String(payload, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
    }
}
