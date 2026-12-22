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
        gate.useUp(55)
        assertEquals(720_000L, gate.lockoutRemaining(stranger, 0))   // the shared wait, not its own 30 s
        val own = AuthGate(burst = 5, newThrottle = { AuthThrottle(baseLockoutMs = 1_000_000) })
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
        val gate = AuthGate(burst = 4, maxAddresses = 2)
        gate.succeeded(owner)
        gate.useUp(10)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
    }

    @Test
    fun oldestPairingLeavesWhenTooManyAddressesPaired() {
        val gate = AuthGate(burst = 1, maxAddresses = 2)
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
        val gate = AuthGate(burst = 16, maxAddresses = 2)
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

    @Test
    fun restartDoesNotGiveNewGuesses() {
        for (start in listOf(0L, 5L, 864_000_000L)) {
            val gate = AuthGate(initialFailures = 60)
            repeat(5) {
                assertEquals(0L, gate.lockoutRemaining(address(it), start))
                gate.failed(address(it), start)
            }
            assertEquals(720_000L, gate.lockoutRemaining(address(5), start))
            assertEquals(65, gate.failures)
        }
    }

    @Test
    fun restartKeepsTheCountForANewCode() {
        val gate = AuthGate(initialFailures = 98)
        assertEquals(listOf(2, 102), (1..120).filter { gate.failed(address(it), 0) })
    }

    @Test
    fun restartAfterAFewWrongCodesLeavesTheRest() {
        val gate = AuthGate(initialFailures = 20)
        gate.useUp(39)
        assertEquals(0L, gate.lockoutRemaining(owner, 0))
        gate.failed(owner, 0)
        assertEquals(720_000L, gate.lockoutRemaining(owner, 0))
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
