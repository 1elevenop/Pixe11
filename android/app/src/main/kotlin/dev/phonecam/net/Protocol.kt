package dev.phonecam.net

import org.json.JSONObject
import java.io.EOFException
import java.io.InputStream
import java.nio.ByteBuffer

/** Raised when the peer sends an unknown message type or an oversize payload. */
class ProtocolException(message: String) : Exception(message)

enum class MsgType(val id: Int) {
    HELLO(1),
    AUTH(2),
    AUTH_OK(3),
    AUTH_FAIL(4),
    VIDEO(5),
    AUDIO(6),
    CONTROL(7),
    STATUS(8),
    CONFIG(9),
    PAIR(10);   // only inside TLS

    companion object {
        private val byId = entries.associateBy { it.id }
        fun from(id: Int): MsgType? = byId[id]
    }
}

/**
 * PhoneCam wire protocol (see protocol.md): frame = type:u8 | len:u32 BE | payload.
 * Must stay byte-identical to pc/phonecam/protocol.py.
 */
object Protocol {
    const val MAX_PAYLOAD = 8 * 1024 * 1024
    const val HEADER_SIZE = 5
    private const val KEYFRAME_BIT = 0x01

    fun frame(type: MsgType, payload: ByteArray): ByteArray {
        require(payload.size <= MAX_PAYLOAD) { "payload too large: ${payload.size}" }
        return ByteBuffer.allocate(HEADER_SIZE + payload.size)
            .put(type.id.toByte())
            .putInt(payload.size)
            .put(payload)
            .array()
    }

    fun json(type: MsgType, obj: JSONObject): ByteArray =
        frame(type, obj.toString().toByteArray(Charsets.UTF_8))

    /** VIDEO payload: flags:u8 (bit0 keyframe) | pts_us:i64 BE | Annex-B data. */
    fun video(keyframe: Boolean, ptsUs: Long, data: ByteArray): ByteArray =
        ByteBuffer.allocate(9 + data.size)
            .put((if (keyframe) KEYFRAME_BIT else 0).toByte())
            .putLong(ptsUs)
            .put(data)
            .array()

    /** AUDIO payload: pts_us:i64 BE | PCM s16le. */
    fun audio(ptsUs: Long, pcm: ByteArray): ByteArray =
        ByteBuffer.allocate(8 + pcm.size)
            .putLong(ptsUs)
            .put(pcm)
            .array()
}

/** Blocking frame parser over a stream. */
class FrameReader(private val input: InputStream, private val maxPayload: Int = Protocol.MAX_PAYLOAD) {
    private val header = ByteArray(Protocol.HEADER_SIZE)

    /**
     * Reads one frame. Throws [EOFException] on EOF (clean or mid-frame) and
     * [ProtocolException] on an unknown type or oversize payload.
     */
    fun read(): Pair<MsgType, ByteArray> {
        readFully(header)
        val rawType = header[0].toInt() and 0xFF
        val len = ByteBuffer.wrap(header, 1, 4).int
        val type = MsgType.from(rawType) ?: throw ProtocolException("unknown message type $rawType")
        if (len < 0 || len > maxPayload) throw ProtocolException("payload too large: ${len.toUInt()}")
        val payload = ByteArray(len)
        readFully(payload)
        return type to payload
    }

    private fun readFully(buf: ByteArray) {
        var off = 0
        while (off < buf.size) {
            val n = input.read(buf, off, buf.size - off)
            if (n < 0) throw EOFException()
            off += n
        }
    }
}
