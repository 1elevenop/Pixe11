package dev.phonecam.net

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UsbTetheringTest {
    @Test fun offeredOnlyOnACableWithoutTethering() {
        assertTrue(offerTethering(connected = true, rndis = false, ncm = false))
        assertFalse(offerTethering(connected = false, rndis = false, ncm = false))
        assertFalse(offerTethering(connected = true, rndis = true, ncm = false))
        assertFalse(offerTethering(connected = true, rndis = false, ncm = true))
    }
}
