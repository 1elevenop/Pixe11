package dev.phonecam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AuthThrottleTest {
    @Test
    fun fourTyposAreFreeAndTheFifthCostsThirtySeconds() {
        val t = AuthThrottle()
        repeat(4) { assertFalse(t.failed(0)); assertEquals(0, t.lockoutRemaining(0)) }
        t.failed(0)
        assertEquals(30_000, t.lockoutRemaining(0))
        assertEquals(1, t.lockoutRemaining(29_999))
        assertEquals(0, t.lockoutRemaining(30_000))
    }

    @Test
    fun lockoutsDoubleUpToOneHour() {
        val t = AuthThrottle()
        var now = 0L
        val lockouts = mutableListOf<Long>()
        repeat(10) {
            repeat(5) { t.failed(now) }
            val wait = t.lockoutRemaining(now)
            lockouts += wait
            now += wait
        }
        assertEquals(
            listOf(30_000L, 60_000, 120_000, 240_000, 480_000, 960_000, 1_920_000, 3_600_000, 3_600_000, 3_600_000),
            lockouts,
        )
        assertEquals(3_600_000, t.lockoutMs(1_000_000))   // no overflow
    }

    @Test
    fun slowGuessingStillLocksOut() {
        val t = AuthThrottle()
        var now = 0L
        repeat(5) { t.failed(now); now += 10 * 60_000 }   // one guess every 10 minutes
        assertTrue(t.lockoutRemaining(now - 10 * 60_000) > 0)
        assertEquals(5, t.failures)
    }

    @Test
    fun codeRotatesEveryTwentyFailures() {
        val t = AuthThrottle()
        val rotations = (1..60).filter { t.failed(it.toLong() * 10_000_000) }
        assertEquals(listOf(20, 40, 60), rotations)
    }

    @Test
    fun successResetsEscalationAndRotationCount() {
        val t = AuthThrottle()
        repeat(19) { t.failed(0) }
        t.succeeded()
        assertEquals(0, t.failures)
        assertEquals(0, t.lockoutRemaining(0))
        repeat(4) { t.failed(0) }
        assertEquals(0, t.lockoutRemaining(0))
        assertFalse(t.failed(0))
        assertEquals(30_000, t.lockoutRemaining(0))   // back to the first, shortest lockout
    }

    @Test
    fun persistedCountKeepsEscalationAfterRestart() {
        val t = AuthThrottle(initialFailures = 35)
        assertEquals(0, t.lockoutRemaining(0))   // the lockout end itself is not persisted
        repeat(4) { t.failed(0) }
        assertTrue(t.failed(0))                  // 40th failure: rotate too (20, 40, ...)
        assertEquals(3_600_000, t.lockoutRemaining(0))
    }

    @Test
    fun bruteForcingTheCodeTakesWeeks() {
        // Time for an attacker to make 10,000 guesses (the whole code space) while never waiting
        // longer than the lockout: at least ~80 days of service uptime.
        val t = AuthThrottle()
        var now = 0L
        repeat(10_000) {
            now += t.lockoutRemaining(now)
            t.failed(now)
        }
        assertTrue("took ${now / 86_400_000} days", now > 80L * 86_400_000)
    }
}
