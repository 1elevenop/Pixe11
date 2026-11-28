package dev.phonecam.net

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.EOFException

class ProtocolTest {
    private fun hex(s: String): ByteArray =
        ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    private fun vectors(): JSONArray {
        val text = javaClass.classLoader!!.getResourceAsStream("vectors.json")!!
            .readBytes().toString(Charsets.UTF_8)
        return JSONArray(text)
    }

    @Test
    fun vectorsMatch() {
        val vs = vectors()
        assertTrue(vs.length() > 0)
        for (i in 0 until vs.length()) {
            val v = vs.getJSONObject(i)
            val name = v.getString("name")
            val type = MsgType.from(v.getInt("type"))!!
            val payload = hex(v.getString("payload_hex"))
            val frame = hex(v.getString("frame_hex"))
            assertArrayEquals(name, frame, Protocol.frame(type, payload))
            val (t, p) = FrameReader(ByteArrayInputStream(frame)).read()
            assertEquals(name, type, t)
            assertArrayEquals(name, payload, p)
        }
    }

    @Test
    fun oversizeRejected() {
        val big = ByteArray(Protocol.MAX_PAYLOAD + 1)
        try {
            Protocol.frame(MsgType.VIDEO, big)
            fail("expected IllegalArgumentException")
        } catch (_: IllegalArgumentException) {
        }
        // Max size itself is allowed.
        assertEquals(5 + Protocol.MAX_PAYLOAD, Protocol.frame(MsgType.VIDEO, ByteArray(Protocol.MAX_PAYLOAD)).size)
        // Reader rejects an oversize length header.
        val hdr = byteArrayOf(5, 0x00, 0x80.toByte(), 0x00, 0x01)
        try {
            FrameReader(ByteArrayInputStream(hdr)).read()
            fail("expected ProtocolException")
        } catch (_: ProtocolException) {
        }
    }

    @Test
    fun unknownTypeRejected() {
        try {
            FrameReader(ByteArrayInputStream(byteArrayOf(99, 0, 0, 0, 0))).read()
            fail("expected ProtocolException")
        } catch (_: ProtocolException) {
        }
        assertNull(MsgType.from(0))
        assertEquals(MsgType.CONFIG, MsgType.from(9))
    }

    @Test
    fun eofHandling() {
        val frame = Protocol.frame(MsgType.AUTH_OK, ByteArray(0))
        val r = FrameReader(ByteArrayInputStream(frame + frame))
        assertEquals(MsgType.AUTH_OK, r.read().first)
        assertEquals(MsgType.AUTH_OK, r.read().first)
        try { r.read(); fail("expected EOF") } catch (_: EOFException) {}
        // Truncated mid-payload.
        val truncated = Protocol.frame(MsgType.AUDIO, ByteArray(20)).copyOf(10)
        try { FrameReader(ByteArrayInputStream(truncated)).read(); fail("expected EOF") } catch (_: EOFException) {}
    }

    @Test
    fun videoAudioPayloadLayout() {
        val v = Protocol.video(true, 123456L, byteArrayOf(0, 0, 0, 1, 0x65))
        assertArrayEquals(hex("01000000000001e2400000000165"), v)
        assertEquals(0, Protocol.video(false, 0, ByteArray(0))[0].toInt())
        val a = Protocol.audio(10000L, byteArrayOf(1, 2))
        assertArrayEquals(hex("000000000000271001" + "02"), a)
    }

    @Test
    fun jsonCompactUtf8() {
        val o = JSONObject().put("reason", "bad_code")
        assertArrayEquals("""{"reason":"bad_code"}""".toByteArray(Charsets.UTF_8), Protocol.json(MsgType.AUTH_FAIL, o).drop(5).toByteArray())
        assertEquals(MsgType.AUTH_FAIL.id, Protocol.json(MsgType.AUTH_FAIL, o)[0].toInt())
    }
}
