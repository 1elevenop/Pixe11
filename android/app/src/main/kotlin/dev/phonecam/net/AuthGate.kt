package dev.phonecam.net

import java.net.Inet4Address
import java.net.InetAddress

/**
 * Decides when a pairing code may be checked. It counts wrong codes for each network address
 * ([addressKey]), and for all addresses together.
 * - **Each address alone:** its own [AuthThrottle] (5 tries, then 30 s, 60 s ... 1 h). It never makes
 *   another address wait.
 * - **All addresses together:** [burst] wrong codes, then one more every [refillMs]. With the defaults
 *   all 10,000 codes take over 80 days, whatever number of addresses the guesses come from. An address
 *   that has paired does not wait for this limit. Its wrong codes still count toward it.
 * - **New code:** every [rotateAfter] wrong codes since the last successful pairing, [failed] asks for
 *   a new pairing code. It is shown only on the phone.
 *
 * Which addresses have paired is known only for the life of this object (one run of the service).
 * [initialFailures] restores the persisted count: the shared limit then starts with what that count
 * leaves of it, but at least [MIN_TRIES]. At most [maxAddresses] addresses are remembered.
 *
 * Every method is thread-safe. One attempt is [lockoutRemaining], the comparison, then [failed] or
 * [succeeded]: the caller holds one lock around all of it, so parallel attempts get no extra tries.
 * `now` is a monotonic clock in ms; it may start anywhere.
 */
class AuthGate(
    private val burst: Int = 60,
    private val refillMs: Long = 720_000,
    private val rotateAfter: Int = 100,
    private val maxAddresses: Int = 256,
    initialFailures: Int = 0,
    private val newThrottle: () -> AuthThrottle = { AuthThrottle() },
) {
    /** Wrong codes from all addresses since the last successful pairing. */
    @get:Synchronized
    var failures: Int = initialFailures.coerceAtLeast(0)
        private set

    private val throttles = LinkedHashMap<String, AuthThrottle>()   // oldest wrong code first
    private val paired = LinkedHashSet<String>()                    // oldest pairing first

    private var sharedTries = (burst - failures).coerceAtLeast(MIN_TRIES).coerceAtMost(burst)
    private var refilledAt: Long? = null   // when the wait for the next shared try began; null: no call yet

    /** Milliseconds until [address] may try a code: the longer of its own and the shared wait; 0 = now. */
    @Synchronized
    fun lockoutRemaining(address: String, now: Long): Long {
        val own = throttles[address]?.lockoutRemaining(now) ?: 0
        return if (address in paired) own else maxOf(own, sharedWait(now))
    }

    /** Records a wrong code from [address]. True when the phone must make a new pairing code now. */
    @Synchronized
    fun failed(address: String, now: Long): Boolean {
        refill(now)
        if (sharedTries > 0) sharedTries--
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
        failures = 0
        paired.remove(address)
        if (paired.size >= maxAddresses) paired.remove(paired.first())
        paired.add(address)   // now the newest
    }

    private fun sharedWait(now: Long): Long {
        val since = refill(now)
        return if (sharedTries > 0) 0 else since + refillMs - now
    }

    /** Adds the shared tries that are due at [now]. Returns when the wait for the next one began. */
    private fun refill(now: Long): Long {
        val since = refilledAt ?: now
        val due = ((now - since) / refillMs).coerceAtLeast(0)
        val full = sharedTries + due >= burst
        sharedTries = if (full) burst else sharedTries + due.toInt()
        return (if (full) now else since + due * refillMs).also { refilledAt = it }
    }

    /** Makes room for a new address: the oldest one without an active lock leaves, else the oldest. */
    private fun dropOne(now: Long) {
        val oldest = throttles.entries.firstOrNull { it.value.lockoutRemaining(now) == 0L } ?: throttles.entries.first()
        throttles.remove(oldest.key)
    }

    private companion object {
        /** Tries that a restart of the service always leaves, so that the owner can pair. */
        const val MIN_TRIES = 5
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
