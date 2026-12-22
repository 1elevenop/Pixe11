package dev.phonecam.net

import java.net.Inet4Address
import java.net.InetAddress

/**
 * Decides when a pairing code may be checked. It counts wrong codes for each network address
 * ([addressKey]), and for all addresses together.
 * - **Each address alone:** its own [AuthThrottle] (5 tries, then 30 s, 60 s ... 1 h). It never makes
 *   another address wait.
 * - **All addresses together:** [burst] wrong codes, then one more every [refillMs]. With the defaults
 *   all 10,000 codes take over 80 days for addresses that have not paired, however many they are and
 *   however often the service restarts. An address that has paired does not wait for this limit. Its
 *   wrong codes still count toward it.
 * - **Reserve:** an address with two wrong codes waits until more than [reserve] of these shared tries
 *   are left. The last [reserve] are for the others: one wrong code, such as an old one that a PC
 *   saved, does not close them.
 * - **New code:** every [rotateAfter] wrong codes since the last successful pairing, [failed] asks for
 *   a new pairing code. It is shown only on the phone.
 *
 * Which addresses have paired or gave wrong codes is known only for the life of this object (one run
 * of the service). Two values go on after a restart, each on its own: [initialFailures] restores
 * [failures], and [initialUsed] (from [usedAtStart]) restores [sharedUsed]. [startedAt] is the clock
 * at the start of the run: the shared limit refills from then on (null: from the first call).
 * At most [maxAddresses] locks and [maxAddresses] pairings are remembered.
 *
 * Every method is thread-safe. One attempt is [lockoutRemaining], the comparison, then [failed] or
 * [succeeded]: the caller holds one lock around all of it, so parallel attempts get no extra tries.
 * `now` is a monotonic clock in ms; it may start anywhere.
 */
class AuthGate(
    private val burst: Int = 60,
    private val refillMs: Long = REFILL_MS,
    private val reserve: Int = 5,
    private val rotateAfter: Int = 100,
    private val maxAddresses: Int = 256,
    initialFailures: Int = 0,
    initialUsed: Int = 0,
    startedAt: Long? = null,
    private val newThrottle: () -> AuthThrottle = { AuthThrottle() },
) {
    init {
        require(reserve in 0 until burst) { "an address with two wrong codes would wait forever" }
    }

    /** Wrong codes from all addresses since the last successful pairing. */
    @get:Synchronized
    var failures: Int = initialFailures.coerceAtLeast(0)
        private set

    /** How many shared tries were used at the last call. A pairing does not change it. */
    @get:Synchronized
    var sharedUsed: Int = initialUsed.coerceIn(0, burst)
        private set
    private var refilledAt: Long? = startedAt   // when the wait for the next shared try began

    private val throttles = LinkedHashMap<String, AuthThrottle>()   // oldest wrong code first
    private val paired = LinkedHashSet<String>()                    // oldest pairing first

    // Wrong codes of each address since it last paired, if ever: 1, or [CLOSES_RESERVE] for that many or
    // more. It has no size limit, so an address that leaves [throttles] does not start again at 0. It
    // stays small: an address that has not paired uses a shared try to get in, so that is 60 of them,
    // then 5 an hour.
    private val wrongCodes = HashMap<String, Int>()

    /** Milliseconds until [address] may try a code: the longer of its own and the shared wait; 0 = now. */
    @Synchronized
    fun lockoutRemaining(address: String, now: Long): Long {
        val own = throttles[address]?.lockoutRemaining(now) ?: 0
        return if (address in paired) own else maxOf(own, sharedWait(address, now))
    }

    /** Records a wrong code from [address]. True when the phone must make a new pairing code now. */
    @Synchronized
    fun failed(address: String, now: Long): Boolean {
        refill(now)
        if (sharedUsed < burst) sharedUsed++
        wrongCodes[address] = ((wrongCodes[address] ?: 0) + 1).coerceAtMost(CLOSES_RESERVE)
        val throttle = throttles.remove(address) ?: newThrottle()
        if (throttles.size >= maxAddresses) dropOne(now)
        throttles[address] = throttle   // now the newest
        throttle.failed(now)
        failures++
        return failures % rotateAfter == 0
    }

    /**
     * Records the right code from [address]: clears its own lock and the total, and marks it as paired.
     * The locks of other addresses and the shared limit stay as they are.
     */
    @Synchronized
    fun succeeded(address: String) {
        throttles[address]?.succeeded()
        wrongCodes.remove(address)
        failures = 0
        paired.remove(address)
        if (paired.size >= maxAddresses) paired.remove(paired.first())
        paired.add(address)   // now the newest
    }

    private fun sharedWait(address: String, now: Long): Long {
        val since = refill(now)
        val usable = if (wrongCodes[address] == CLOSES_RESERVE) burst - reserve else burst
        val missing = sharedUsed - usable + 1   // tries that must come back first
        return if (missing <= 0) 0 else since + missing * refillMs - now
    }

    /** Gives back the shared tries that are due at [now]. Returns when the wait for the next one began. */
    private fun refill(now: Long): Long {
        val since = refilledAt ?: now
        val due = ((now - since) / refillMs).coerceAtLeast(0)
        val full = due >= sharedUsed
        sharedUsed = if (full) 0 else sharedUsed - due.toInt()
        return (if (full) now else since + due * refillMs).also { refilledAt = it }
    }

    /** Makes room for a new address: the oldest one without an active lock leaves, else the oldest. */
    private fun dropOne(now: Long) {
        val oldest = throttles.entries.firstOrNull { it.value.lockoutRemaining(now) == 0L } ?: throttles.entries.first()
        throttles.remove(oldest.key)
    }

    companion object {
        private const val REFILL_MS = 720_000L
        private const val CLOSES_RESERVE = 2   // wrong codes of one address

        /**
         * The used part of the shared limit when the service starts at [wallNow]: the saved [sharedUsed]
         * ([used]), minus one for every full 12 minutes since [savedAt]. Both are wall-clock times in ms.
         * A clock that went back gives no credit at this start (see [creditFrom] for the next ones).
         */
        fun usedAtStart(used: Int, savedAt: Long, wallNow: Long): Int {
            val credit = ((wallNow - savedAt) / REFILL_MS).coerceAtLeast(0)
            return (used - credit).coerceAtLeast(0).toInt()
        }

        /**
         * The time that the used part counts from, for the starts after the one at [wallNow]: [savedAt],
         * or [wallNow] when the clock was ahead at the save. Without this there would be no credit until
         * the clock passes [savedAt].
         */
        fun creditFrom(savedAt: Long, wallNow: Long): Long = minOf(savedAt, wallNow)
    }
}

/**
 * What [AuthGate] counts as one address. IPv4 and link-local IPv6: the whole address, without a scope
 * (`%wlan0`), which can change. Other IPv6: the /64 network, because one device has many addresses in it.
 */
fun addressKey(a: InetAddress): String {
    // From the bytes: this drops the scope, and gives a plain IPv4 address for an IPv4-mapped one.
    val plain = InetAddress.getByAddress(a.address)
    if (plain is Inet4Address || plain.isLinkLocalAddress) return plain.hostAddress.orEmpty()
    val network = plain.address.also { it.fill(0, fromIndex = 8) }
    return "${InetAddress.getByAddress(network).hostAddress}/64"
}
