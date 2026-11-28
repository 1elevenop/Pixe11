package dev.phonecam

import dev.phonecam.net.firstIpv4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.util.Locale
import java.util.Random

class PairingTest {
    @Test
    fun codeIsAlwaysFourAsciiDigits() {
        val rnd = Random(42)
        val seen = HashSet<String>()
        repeat(20_000) {
            val c = generatePairingCode(rnd)
            assertTrue(c, c.length == 4 && c.all { it in '0'..'9' })
            seen += c
        }
        assertTrue(seen.any { it.startsWith("0") })   // leading zeros are kept
        assertTrue(seen.size > 8000)                  // spreads over the 10k space
    }

    @Test
    fun rotatedCodeDiffersFromTheOldOne() {
        val rnd = Random(7)
        repeat(1000) {
            val old = generatePairingCode(rnd)
            assertTrue(generatePairingCode(rnd, avoid = old) != old)
        }
        // a generator that keeps producing the avoided code is retried until it does not
        val seq = intArrayOf(1234, 1234, 42).iterator()
        val stuck = object : Random() { override fun nextInt(bound: Int) = seq.next() }
        assertEquals("0042", generatePairingCode(stuck, avoid = "1234"))
    }

    @Test
    fun codeIgnoresDefaultLocaleDigits() {
        val old = Locale.getDefault()
        try {
            Locale.setDefault(Locale.forLanguageTag("ar-EG"))   // Arabic-Indic digits for %d
            val c = generatePairingCode(Random(1))
            assertTrue(c, c.all { it in '0'..'9' })
        } finally {
            Locale.setDefault(old)
        }
    }

    @Test
    fun firstIpv4SkipsIpv6AndLoopback() {
        val addrs = listOf(
            InetAddress.getByName("fe80::1"),
            InetAddress.getByName("127.0.0.1"),
            InetAddress.getByName("192.168.1.23"),
            InetAddress.getByName("10.0.0.2"),
        )
        assertEquals("192.168.1.23", firstIpv4(addrs))
        assertNull(firstIpv4(listOf(InetAddress.getByName("::1"))))
    }
}
