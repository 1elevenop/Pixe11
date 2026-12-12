package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SendingTest {
    @Test fun cameraOnMicOffByDefault() = assertEquals(Sending(video = true, audio = false), Sending())

    @Test fun micDefaultsOffOnlyOnANewInstall() {
        assertFalse(defaultAudio(freshInstall = true))
        assertTrue(defaultAudio(freshInstall = false))  // updated from a version that always sent the mic
    }

    @Test fun eitherCanBeSwitchedOff() {
        val both = Sending(video = true, audio = true)
        assertEquals(Sending(video = false, audio = true), both.with(video = false))
        assertEquals(Sending(video = true, audio = false), both.with(audio = false))
    }

    @Test fun theLastOneOnStaysOn() {
        val micOnly = Sending(video = false, audio = true)
        assertEquals(micOnly, micOnly.with(audio = false))
        val camOnly = Sending(video = true, audio = false)
        assertEquals(camOnly, camOnly.with(video = false))
        assertEquals(Sending(), Sending().with(video = false, audio = false))
    }

    @Test fun switchingBackOn() {
        assertEquals(Sending(video = true, audio = true), Sending(video = false, audio = true).with(video = true))
        assertEquals(Sending(video = true, audio = true), Sending().with(audio = true))
    }
}
