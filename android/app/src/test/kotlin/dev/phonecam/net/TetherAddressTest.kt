package dev.phonecam.net

import java.net.InetAddress
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TetherAddressTest {
    private fun iface(name: String, vararg ips: String) = name to ips.map { InetAddress.getByName(it) }

    @Test fun picksTheTetheringInterface() {
        val wifi = iface("wlan0", "192.168.1.5")
        for (name in listOf("rndis0", "usb0", "ncm0")) {
            assertEquals("192.168.42.129", tetherIpv4(listOf(wifi, iface(name, "fe80::1", "192.168.42.129"))))
        }
    }

    @Test fun nullWithoutTethering() {
        assertNull(tetherIpv4(emptyList()))
        assertNull(tetherIpv4(listOf(iface("wlan0", "192.168.1.5"), iface("rmnet_data0", "10.2.3.4"))))
        assertNull(tetherIpv4(listOf(iface("rndis0", "fe80::1"))))   // up, no IPv4 yet
    }
}
