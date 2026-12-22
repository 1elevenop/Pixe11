package dev.phonecam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.Inet6Address
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import kotlin.concurrent.thread

class AuthGateTest {
    private val owner = "10.0.0.2"
    private val stranger = "10.0.0.66"
    private val hour = 3_600_000L
    private val wall = 1_800_000_000_000L   // a wall-clock time in ms

    /** Address number [n], a different one for every n below 16 million. */
    private fun address(n: Int) = "11.${n shr 16}.${(n shr 8) and 255}.${n and 255}"

    /** One wrong code from each of [n] new addresses, all at [now]. */
    private fun AuthGate.useUp(n: Int, now: Long = 0) = repeat(n) { failed(address(it), now) }

    // -- each address alone

    @Test
    fun strangerCannotLockOutAnotherAddress() {
        val gate = AuthGate()
        var now = 0L
        repeat(90) {
            now += gate.lockoutRemaining(stranger, now)
            gate.failed(stranger, now)
            assertEquals("after wrong code ${it + 1}", 0L, gate.lockoutRemaining(owner, now))
        }
    }

    @Test
    fun successClearsOnlyItsOwnLock() {
        val gate = AuthGate()
        repeat(5) { gate.failed(stranger, 0) }
        repeat(4) { gate.failed(owner, 0) }
        gate.succeeded(owner)
        assertEquals(0, gate.failures)
        assertEquals(30_000L, gate.lockoutRemaining(stranger, 0))
        repeat(4) { gate.failed(owner, 0) }
        assertEquals(0L, gate.lockoutRemaining(owner, 0))   // counts from zero again
        gate.failed(owner, 0)
        assertEquals(30_000L, gate.lockoutRemaining(owner, 0))
    }

    // -- all addresses together

    @Test
    fun sharedLimitGivesOneMoreTryEveryTwelveMinutes() {
        for (start in listOf(0L, 5L, 864_000_000L)) {
            val gate = AuthGate()
            assertEquals(0L, gate.lockoutRemaining(owner, start))
            gate.useUp(59, start)
            assertEquals(0L, gate.lockoutRemaining(owner, start))
            gate.failed(address(59), start)
            assertEquals(720_000L, gate.lockoutRemaining(owner, start))
            assertEquals(1L, gate.lockoutRemaining(owner, start + 719_999))
            assertEquals(0L, gate.lockoutRemaining(owner, start + 720_000))
            gate.failed(address(60), start + 1_000_000)   // the time since the last refill is kept
            assertEquals(440_000L, gate.lockoutRemaining(owner, start + 1_000_000))
        }
    }

    @Test
    fun quietTimeNeverSavesUpMoreThanTheBurst() {
        val gate = AuthGate()
        gate.lockoutRemaining(owner, 0)
        val now = 864_000_000L
        gate.useUp(60, now)
        assertEquals(720_000L, gate.lockoutRemaining(owner, now))
    }

    @Test
    fun theLongerWaitCounts() {
        val gate = AuthGate()
        repeat(5) { gate.failed(stranger, 0) }
        gate.useUp(50)
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))   // the shared wait, not its own 30 s
        val own = AuthGate(burst = 5, reserve = 0, newThrottle = { AuthThrottle(baseLockoutMs = 1_000_000) })
        repeat(5) { own.failed(stranger, 0) }
        assertEquals(1_000_000L, own.lockoutRemaining(stranger, 0))
        assertEquals(720_000L, own.lockoutRemaining(owner, 0))
    }

    @Test
    fun newAddressForEveryGuessStillTakesWeeks() {
        val gate = AuthGate()
        var now = 0L
        repeat(10_000) {
            now += gate.lockoutRemaining(address(it), now)
            gate.failed(address(it), now)
        }
        assertTrue("took ${now / 86_400_000} days", now > 80L * 86_400_000)
    }

    @Test
    fun pairingGivesNoSharedTriesBack() {
        val gate = AuthGate()
        gate.useUp(60)
        gate.succeeded(owner)
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))
        assertEquals(60, gate.sharedUsed)
    }

    @Test
    fun usedPartIsTheOneAtTheLastWrongCode() {
        val gate = AuthGate()
        assertEquals(0, gate.sharedUsed)
        gate.useUp(3)
        assertEquals(3, gate.sharedUsed)
        gate.failed(owner, 1_440_000)   // two came back, one is used
        assertEquals(2, gate.sharedUsed)
        gate.failed(owner, 864_000_000)
        assertEquals(1, gate.sharedUsed)
    }

    // -- the reserve: the last shared tries are for addresses with fewer than two wrong codes

    @Test
    fun addressWithTwoWrongCodesLeavesTheReserveToOthers() {
        val gate = AuthGate()
        repeat(2) { gate.failed(stranger, 0) }
        gate.failed(owner, 0)                                          // one wrong code only
        gate.useUp(51)
        assertEquals(0L, gate.lockoutRemaining(stranger, 0))           // 6 left
        gate.failed(address(51), 0)
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))     // 5 left
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        for (n in 52..56) gate.failed(address(n), 0)
        assertEquals(720_000L, gate.lockoutRemaining(owner, 0))        // 0 left
        assertEquals(4_320_000L, gate.lockoutRemaining(stranger, 0))   // the true wait: until 6 are left
        assertEquals(0L, gate.lockoutRemaining(owner, 720_000))
        assertEquals(1L, gate.lockoutRemaining(stranger, 4_319_999))
        assertEquals(0L, gate.lockoutRemaining(stranger, 4_320_000))
    }

    @Test
    fun oneWrongCodeDoesNotCloseTheReserve() {
        val end = 600_000L
        for (used in listOf(40, 50, 54, 55)) {
            val gate = AuthGate(initialUsed = used, startedAt = 0)
            var now = 0L
            while (now <= end) {   // another address guesses for 10 minutes and waits out each lock
                gate.failed(stranger, now)
                now += gate.lockoutRemaining(stranger, now)
            }
            assertEquals("$used used", 0L, gate.lockoutRemaining(owner, end))
            gate.failed(owner, end)   // the code that the PC saved before the phone changed it
            assertEquals("$used used", 0L, gate.lockoutRemaining(owner, end))
            gate.succeeded(owner)
            assertEquals(0, gate.failures)
        }
    }

    @Test
    fun addressThatLeftTheFullMapIsNotNewAgain() {
        for (before in 1..2) {
            val gate = AuthGate(burst = 10, maxAddresses = 2)
            repeat(before) { gate.failed(stranger, 0) }
            gate.useUp(3)   // the map holds only the last two
            repeat(2 - before) { gate.failed(stranger, 0) }
            assertEquals("$before before", 720_000L, gate.lockoutRemaining(stranger, 0))   // 5 left
            assertEquals(0L, gate.lockoutRemaining(owner, 0))
        }
    }

    @Test
    fun pairedAddressThatLeftTheListMayUseTheReserve() {
        val gate = AuthGate(burst = 10, maxAddresses = 1)
        repeat(2) { gate.failed(owner, 0) }
        gate.succeeded(owner)
        gate.succeeded("10.0.0.3")   // the list holds only the last one
        gate.useUp(3)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        gate.useUp(5)
        assertEquals(720_000L, gate.lockoutRemaining(owner, 0))
    }

    // -- an address that paired

    @Test
    fun pairedAddressSkipsTheSharedLimit() {
        val gate = AuthGate()
        gate.succeeded(owner)
        gate.useUp(60)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        assertTrue(gate.lockoutRemaining(stranger, 0) > 0)
        gate.failed(owner, 0)   // still allowed, with no shared try left to use
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))   // and the shared wait did not grow
    }

    @Test
    fun wrongCodeFromAPairedAddressUsesASharedTry() {
        val gate = AuthGate()
        gate.succeeded(owner)
        gate.failed(owner, 0)
        gate.useUp(59)
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))
    }

    @Test
    fun pairedAddressStillHasItsOwnLock() {
        val gate = AuthGate()
        gate.succeeded(owner)
        repeat(5) { gate.failed(owner, 0) }
        assertEquals(30_000L, gate.lockoutRemaining(owner, 0))
    }

    @Test
    fun wrongCodesFromOthersNeverUnpairAnAddress() {
        val gate = AuthGate(burst = 4, reserve = 0, maxAddresses = 2)
        gate.succeeded(owner)
        gate.useUp(10)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
    }

    @Test
    fun oldestPairingLeavesWhenTooManyAddressesPaired() {
        val gate = AuthGate(burst = 1, reserve = 0, maxAddresses = 2)
        listOf("a", "b", "a", "c").forEach { gate.succeeded(it) }   // "a" paired again after "b"
        gate.failed(stranger, 0)
        assertEquals(listOf(0L, 720_000L, 0L), listOf("a", "b", "c").map { gate.lockoutRemaining(it, 0) })
    }

    // -- the full map

    @Test
    fun fullMapDropsAddressesWithoutALockFirst() {
        val gate = AuthGate(maxAddresses = 3)
        repeat(5) { gate.failed("locked", 0) }
        repeat(4) { gate.failed("older", 0) }
        repeat(4) { gate.failed("newer", 0) }
        gate.failed("extra", 0)                     // "older" leaves
        assertEquals(30_000L, gate.lockoutRemaining("locked", 0))
        gate.failed("newer", 0)                     // its fifth: it was kept
        assertEquals(30_000L, gate.lockoutRemaining("newer", 0))
        gate.failed("older", 0)                     // its first again
        assertEquals(0L, gate.lockoutRemaining("older", 0))
    }

    @Test
    fun fullMapOfLockedAddressesDropsTheOldest() {
        val gate = AuthGate(burst = 16, reserve = 0, maxAddresses = 2)
        for (a in listOf("a", "b", "c")) repeat(5) { gate.failed(a, 0) }
        assertEquals(listOf(0L, 30_000L, 30_000L), listOf("a", "b", "c").map { gate.lockoutRemaining(it, 0) })
        gate.failed("a", 0)                         // the sixteenth: the shared limit did not forget
        assertEquals(720_000L, gate.lockoutRemaining("a", 0))
    }

    // -- new code

    @Test
    fun codeChangesAfterHundredWrongCodes() {
        val gate = AuthGate()
        var now = 0L
        var hundredAt = 0L
        val changes = (1..250).filter { n ->
            now += gate.lockoutRemaining(stranger, now)
            if (n == 100) hundredAt = now
            gate.failed(stranger, now)
        }
        assertEquals(listOf(100, 200), changes)
        assertTrue("took ${hundredAt / 60_000} min", hundredAt > 12L * 3_600_000)
    }

    @Test
    fun successRestartsTheCountForANewCode() {
        val gate = AuthGate()
        gate.useUp(99)
        gate.succeeded(owner)
        assertEquals(listOf(100), (1..150).filter { gate.failed(address(it), 0) })
    }

    // -- restart

    /** The used part of the shared limit for a run that starts [offMs] after [used] was saved. */
    private fun usedAfter(used: Int, offMs: Long) = AuthGate.usedAtStart(used, savedAt = wall, wallNow = wall + offMs)

    @Test
    fun restartDoesNotGiveNewGuesses() {
        for (start in listOf(0L, 5L, 864_000_000L, -864_000_000L)) {
            val full = AuthGate(initialFailures = 60, initialUsed = 60, startedAt = start)
            assertEquals(720_000L, full.lockoutRemaining(owner, start))
            assertEquals(60, full.failures)
            val gate = AuthGate(initialUsed = 57, startedAt = start)
            repeat(3) {
                assertEquals(0L, gate.lockoutRemaining(address(it), start))
                gate.failed(address(it), start)
            }
            assertEquals(720_000L, gate.lockoutRemaining(address(3), start))
        }
    }

    @Test
    fun restartEndsTheWaitOfAnAddressWhenATryIsLeft() {
        for (used in listOf(50, 53, 54, 55)) {
            val before = AuthGate(initialUsed = used, startedAt = 0)
            repeat(5) { before.failed(owner, 0) }   // its own lock, and the reserve is closed
            assertTrue(before.lockoutRemaining(owner, 0) >= 30_000)
            val after = AuthGate(initialUsed = usedAfter(before.sharedUsed, 0), startedAt = 0)
            val left = 60 - after.sharedUsed
            assertEquals("$left left", if (left > 0) 0L else 720_000L, after.lockoutRemaining(owner, 0))
        }
    }

    @Test
    fun refillBeginsWithTheServiceNotWithTheFirstConnection() {
        for (start in listOf(0L, 5L, 864_000_000L, -864_000_000L)) {
            val gate = AuthGate(initialUsed = 60, startedAt = start)
            assertEquals(0L, gate.lockoutRemaining(owner, start + 720_000))
            gate.failed(owner, start + 720_000)
            assertEquals(720_000L, gate.lockoutRemaining(address(0), start + 720_000))
        }
    }

    @Test
    fun restartKeepsTheCountForANewCode() {
        val gate = AuthGate(initialFailures = 98)
        assertEquals(listOf(2, 102), (1..120).filter { gate.failed(address(it), 0) })
    }

    @Test
    fun countForANewCodeDoesNotChangeTheSharedLimit() {
        val gate = AuthGate(initialFailures = 1_000)
        gate.useUp(59)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
    }

    @Test
    fun restartAfterAFewWrongCodesLeavesTheRest() {
        val gate = AuthGate(initialUsed = 20)
        gate.useUp(39)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        gate.failed(owner, 0)
        assertEquals(720_000L, gate.lockoutRemaining(address(39), 0))
    }

    @Test
    fun sharedLimitRefillsWhileTheServiceIsOff() {
        assertEquals(60, usedAfter(60, 0))
        assertEquals(60, usedAfter(60, 719_999))
        assertEquals(59, usedAfter(60, 720_000))
        assertEquals(59, usedAfter(60, 1_439_999))
        assertEquals(35, usedAfter(60, 5 * hour))
        assertEquals(0, usedAfter(60, 12 * hour))
        assertEquals(0, usedAfter(60, 24_000 * hour))
        assertEquals(0, AuthGate.usedAtStart(0, savedAt = 0, wallNow = wall))   // nothing saved yet
    }

    @Test
    fun aClockThatWentBackGivesNoCredit() {
        for (back in listOf(1L, 720_000L, 24_000 * hour, wall)) assertEquals(60, usedAfter(60, -back))
    }

    @Test
    fun aTimeSavedAheadOfTheClockGivesCreditFromTheStartOn() {
        val ahead = wall + 24 * hour
        assertEquals(60, AuthGate.usedAtStart(60, savedAt = ahead, wallNow = wall))
        val at = AuthGate.creditFrom(savedAt = ahead, wallNow = wall)   // what the service saves at this start
        assertEquals(wall, at)
        assertEquals(58, AuthGate.usedAtStart(60, savedAt = at, wallNow = wall + 1_440_000))
        // Any other time stays: starts that are less than 12 minutes apart must not lose the credit.
        for (savedAt in listOf(0L, wall - 660_000, wall)) assertEquals(savedAt, AuthGate.creditFrom(savedAt, wall))
    }

    @Test
    fun oneAddressCannotEmptyTheLimitAfterARestart() {
        // The used part that was saved, and the minutes until the next start. At least 3 tries are left.
        for ((saved, minutes) in listOf(0 to 0, 25 to 0, 40 to 0, 55 to 0, 57 to 0, 58 to 12, 59 to 24, 60 to 36)) {
            val gate = AuthGate(initialFailures = saved, initialUsed = usedAfter(saved, minutes * 60_000L), startedAt = 0)
            var now = 0L
            while (now < 12 * hour) {
                val at = "$saved used, after ${now / 1000} s"
                assertEquals(at, 0L, gate.lockoutRemaining(owner, now))
                gate.failed(stranger, now)
                assertEquals(at, 0L, gate.lockoutRemaining(owner, now))
                now += gate.lockoutRemaining(stranger, now)
            }
        }
    }

    @Test
    fun oneAddressCanUseOnlyTwoOfTheLastTries() {
        // With 0 to 2 left, the first two guesses of a new address may take what is left and what comes
        // back first. After that the tries that come back are for the others.
        for ((saved, minutes) in listOf(58 to 0, 59 to 0, 60 to 12, 60 to 0)) {
            val gate = AuthGate(initialUsed = usedAfter(saved, minutes * 60_000L), startedAt = 0)
            val left = 60 - gate.sharedUsed
            var now = 0L
            repeat(2) {
                now += gate.lockoutRemaining(stranger, now)
                gate.failed(stranger, now)
            }
            assertEquals("$left left", (2 - left) * 720_000L, now)
            assertEquals(720_000L, gate.lockoutRemaining(owner, now))
            assertEquals(4_320_000L, gate.lockoutRemaining(stranger, now))
            now += 720_000
            while (now < 12 * hour) {
                assertEquals(0L, gate.lockoutRemaining(owner, now))
                now += gate.lockoutRemaining(stranger, now)
                gate.failed(stranger, now)
                assertEquals(0L, gate.lockoutRemaining(owner, now))
            }
        }
    }

    @Test
    fun aPairingAndARestartGiveNoNewTries() {
        for (hours in listOf(1, 3, 6, 24)) {
            val run = hours * hour
            var guesses = 0
            var failures = 0   // what the service saves: this at every change,
            var used = 0       // and these two at every wrong code
            var usedAt = 0L
            var startWall = wall
            while (guesses < 10_000) {
                val start = startWall % 1_000_003   // the monotonic clock starts anywhere
                val gate = AuthGate(
                    initialFailures = failures, startedAt = start,
                    initialUsed = AuthGate.usedAtStart(used, usedAt, wallNow = startWall),
                )
                var t = 0L
                var paired = false
                while (guesses < 10_000) {
                    t += gate.lockoutRemaining(address(guesses), start + t)
                    if (!paired && t >= run - 1_200_000) {   // late in the run; more guesses follow
                        gate.succeeded(owner)
                        failures = gate.failures
                        paired = true
                    }
                    if (t >= run) break
                    gate.failed(address(guesses++), start + t)
                    failures = gate.failures
                    used = gate.sharedUsed
                    usedAt = startWall + t
                }
                startWall += run
            }
            val days = (usedAt - wall) / (24 * hour)
            assertTrue("runs of $hours h: $days days", days > 80)
        }
    }

    // -- threads

    @Test(timeout = 10000)
    fun wrongCodesFromManyThreadsAreAllCounted() {
        val gate = AuthGate(burst = 10_000, rotateAfter = 1_000_000)
        val go = CountDownLatch(1)
        val threads = List(8) { t ->
            thread {
                go.await()
                repeat(1_000) {
                    gate.lockoutRemaining(address(it), 0)
                    gate.failed(address(t * 1_000 + it), 0)
                }
            }
        }
        go.countDown()
        threads.forEach { it.join() }
        assertEquals(8_000, gate.failures)
    }

    // -- address keys

    private fun key(address: String) = addressKey(InetAddress.getByName(address))

    private fun scoped(address: String, scope: Int) =
        Inet6Address.getByAddress(null, InetAddress.getByName(address).address, scope)

    @Test
    fun ipv4AddressesAreWhole() {
        assertEquals("192.168.1.20", key("192.168.1.20"))
        assertNotEquals(key("192.168.1.20"), key("192.168.1.21"))
        assertNotEquals(key("169.254.1.1"), key("169.254.1.2"))
    }

    @Test
    fun ipv6AddressesOfOneNetworkAreOne() {
        assertEquals(key("2001:db8:1:2::1"), key("2001:db8:1:2:a:b:c:d"))
        assertNotEquals(key("2001:db8:1:2::1"), key("2001:db8:1:3::1"))
        assertEquals(key("fd00:1:2:3::1"), key("fd00:1:2:3::2"))
        assertNotEquals(key("fe80::1"), key("fe80::2"))
    }

    @Test
    fun linkLocalKeyDoesNotDependOnTheScope() {
        assertEquals("%3", scoped("fe80::1", 3).hostAddress!!.takeLast(2))   // the scope is in the address
        assertEquals(key("fe80::1"), addressKey(scoped("fe80::1", 3)))
        assertEquals(addressKey(scoped("fe80::1", 3)), addressKey(scoped("fe80::1", 7)))
        assertNotEquals(addressKey(scoped("fe80::1", 3)), addressKey(scoped("fe80::2", 3)))
    }

    @Test
    fun ipv4MappedAddressIsTheIpv4Address() {
        // InetAddress.getByAddress would already turn these bytes into an Inet4Address.
        val bytes = ByteArray(10) + byteArrayOf(-1, -1, 192.toByte(), 168.toByte(), 1, 20)
        val mapped: InetAddress = Inet6Address.getByAddress(null, bytes, 0)
        assertTrue(mapped is Inet6Address)
        assertEquals("192.168.1.20", addressKey(mapped))
    }
}
