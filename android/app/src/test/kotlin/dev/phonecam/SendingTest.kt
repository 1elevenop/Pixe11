package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Test

class SendingTest {
    @Test fun bothOnByDefault() = assertEquals(Sending(video = true, audio = true), Sending())

    @Test fun eitherCanBeSwitchedOff() {
        assertEquals(Sending(video = false, audio = true), Sending().with(video = false))
        assertEquals(Sending(video = true, audio = false), Sending().with(audio = false))
    }

    @Test fun theLastOneOnStaysOn() {
        val micOnly = Sending(video = false, audio = true)
        assertEquals(micOnly, micOnly.with(audio = false))
        val camOnly = Sending(video = true, audio = false)
        assertEquals(camOnly, camOnly.with(video = false))
        assertEquals(Sending(), Sending().with(video = false, audio = false))
    }

    @Test fun switchingBackOn() {
        assertEquals(Sending(), Sending(video = false, audio = true).with(video = true))
    }
}
