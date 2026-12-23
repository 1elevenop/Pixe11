package dev.phonecam.net

/**
 * How long one address waits after wrong codes ([AuthGate] keeps one of these for each address). It
 * counts wrong codes since that address last paired. There is no sliding window, so slow guessing
 * still adds up.
 * - Every [failuresPerLockout] failures, every AUTH is refused for a lockout. The lockout doubles
 *   each time: [baseLockoutMs], then 2x, 4x and so on, capped at [maxLockoutMs]. With the defaults
 *   that is 5 free tries, then 30 s, 60 s, 120 s ... 1 h, so about 5 guesses an hour after the
 *   first ~40. A user's typos cost at most a 30 s wait.
 * - A successful AUTH resets it.
 *
 * Not thread-safe: callers synchronize.
 */
class AuthThrottle(
    private val failuresPerLockout: Int = 5,
    private val baseLockoutMs: Long = 30_000,
    private val maxLockoutMs: Long = 3_600_000,
) {
    /** Wrong codes since the last successful pairing. */
    var failures: Int = 0
        private set
    private var lockedUntil = Long.MIN_VALUE

    /** Milliseconds left in the current lockout at [now]; 0 when an attempt may be checked. */
    fun lockoutRemaining(now: Long): Long = if (now < lockedUntil) lockedUntil - now else 0

    /** Records a wrong code at [now]. */
    fun failed(now: Long) {
        failures++
        if (failures % failuresPerLockout == 0) lockedUntil = now + lockoutMs(failures / failuresPerLockout)
    }

    fun succeeded() {
        failures = 0
        lockedUntil = Long.MIN_VALUE
    }

    /** Length of the [n]th lockout (1-based) since the last success. */
    fun lockoutMs(n: Int): Long {
        var ms = baseLockoutMs
        repeat((n - 1).coerceIn(0, 62)) {
            if (ms >= maxLockoutMs) return maxLockoutMs
            ms *= 2
        }
        return ms.coerceAtMost(maxLockoutMs)
    }
}
