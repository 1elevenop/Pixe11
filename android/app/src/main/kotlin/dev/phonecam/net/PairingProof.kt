package dev.phonecam.net

import java.net.URLDecoder
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Pairing calculations: proofs, the 6 digits and the QR text. No I/O.
 * The PC copy is phonecam/pairing.py; protocol/pairing_vectors.json checks both.
 */
object PairingProof {
    private const val SECRET_LEN = 16
    private const val HASH_LEN = 32 // F and both nonces
    private const val MAX_QR_NAME = 24 // characters after percent encoding; a long code is hard to scan
    private const val QR_PREFIX = "pixe11:1:"
    // An unbounded repeat of a group overflows the stack on a long text.
    private val QR = Regex("$QR_PREFIX([0-9a-f]{32}):((?:[A-Za-z0-9._~-]|%[0-9A-F]{2}){0,$MAX_QR_NAME})")

    /** What [who] ("pc" or "phone") sends to show that it knows the QR secret. */
    fun proof(secret: ByteArray, who: String, f: ByteArray, np: ByteArray, nh: ByteArray): ByteArray {
        check(secret, SECRET_LEN, "secret")
        require(who == "pc" || who == "phone") { "who must be \"pc\" or \"phone\"" }
        checkExchange(f, np, nh)
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(secret, "HmacSHA256"))
        return mac.doFinal(who.toByteArray() + f + np + nh)
    }

    fun commit(nh: ByteArray): ByteArray {
        check(nh, HASH_LEN, "nh")
        return sha256("commit".toByteArray() + nh)
    }

    fun digits(f: ByteArray, np: ByteArray, nh: ByteArray): String {
        checkExchange(f, np, nh)
        val hash = sha256("digits".toByteArray() + f + np + nh)
        val first = hash.take(4).fold(0L) { n, b -> (n shl 8) or (b.toLong() and 0xff) }
        return (first % 1_000_000).toString().padStart(6, '0')
    }

    /** The text of the QR code. A long name is cut between characters. */
    fun qrText(secret: ByteArray, name: String): String {
        check(secret, SECRET_LEN, "secret")
        val encoded = StringBuilder()
        var i = 0
        while (i < name.length) {
            val next = i + Character.charCount(name.codePointAt(i))
            val piece = percentEncode(name.substring(i, next))
            if (encoded.length + piece.length > MAX_QR_NAME) break
            encoded.append(piece)
            i = next
        }
        return QR_PREFIX + secret.joinToString("") { hexByte(it) } + ":" + encoded
    }

    /** Secret and name, or null for any text that [qrText] cannot produce. */
    fun parseQr(text: String): Pair<ByteArray, String>? {
        val (hex, encoded) = QR.matchEntire(text)?.destructured ?: return null
        val secret = hex.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
        // The pattern rules out "+" and broken escapes, so URLDecoder only undoes %XX here.
        val name = URLDecoder.decode(encoded, "UTF-8")
        // Writing it again catches a long name, bad UTF-8 and needless escapes.
        return if (qrText(secret, name) == text) secret to name else null
    }

    private fun check(value: ByteArray, length: Int, name: String) {
        require(value.size == length) { "$name must be $length bytes, not ${value.size}" }
    }

    private fun checkExchange(f: ByteArray, np: ByteArray, nh: ByteArray) {
        check(f, HASH_LEN, "f")
        check(np, HASH_LEN, "np")
        check(nh, HASH_LEN, "nh")
    }

    private fun sha256(data: ByteArray) = MessageDigest.getInstance("SHA-256").digest(data)

    private fun hexByte(b: Byte) = (b.toInt() and 0xff).toString(16).padStart(2, '0')

    // As Python's quote(safe=""). URLEncoder differs on space, "*" and "~".
    private fun percentEncode(s: String): String =
        s.toByteArray().joinToString("") {
            val c = (it.toInt() and 0xff).toChar()
            if (c in 'A'..'Z' || c in 'a'..'z' || c in '0'..'9' || c in "-_.~") {
                c.toString()
            } else {
                "%" + hexByte(it).uppercase()
            }
        }
}
