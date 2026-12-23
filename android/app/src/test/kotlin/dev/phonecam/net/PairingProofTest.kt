package dev.phonecam.net

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

class PairingProofTest {
    private fun hex(s: String): ByteArray =
        ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    private val v = JSONObject(
        javaClass.classLoader!!.getResourceAsStream("pairing_vectors.json")!!
            .readBytes().toString(Charsets.UTF_8),
    )
    private val secret = hex(v.getString("secret"))
    private val f = hex(v.getString("f"))
    private val np = hex(v.getString("np"))
    private val nh = hex(v.getString("nh"))
    private val prefix = "pixe11:1:${v.getString("secret")}:"

    private fun assertParses(name: String, text: String) {
        val (s, n) = PairingProof.parseQr(text)!!
        assertArrayEquals(secret, s)
        assertEquals(name, n)
    }

    @Test
    fun vectorsMatch() {
        assertArrayEquals(hex(v.getString("pc_proof")), PairingProof.proof(secret, "pc", f, np, nh))
        assertArrayEquals(hex(v.getString("phone_proof")), PairingProof.proof(secret, "phone", f, np, nh))
        assertArrayEquals(hex(v.getString("commit")), PairingProof.commit(nh))
        assertEquals(v.getString("digits"), PairingProof.digits(f, np, nh))
        assertEquals(v.getString("qr"), PairingProof.qrText(secret, "Desk PC"))
        assertParses("Desk PC", v.getString("qr"))
    }

    @Test
    fun digitsKeepLeadingZeros() {
        // The hash starts with a byte >= 0x80, so this also checks that it is read unsigned.
        val n = ByteArray(32).also { it[31] = 10 }
        assertEquals("009767", PairingProof.digits(f, np, n))
    }

    @Test
    fun nameIsPercentEncoded() {
        assertEquals(prefix + "a%20b%2A~%2B-_.", PairingProof.qrText(secret, "a b*~+-_."))
        val name = "Desk: आ"
        val text = PairingProof.qrText(secret, name)
        assertEquals(prefix + "Desk%3A%20%E0%A4%86", text)
        assertParses(name, text)
        assertParses("", PairingProof.qrText(secret, ""))
    }

    @Test
    fun longNameIsCutBetweenCharacters() {
        val smile = "\uD83D\uDE00"
        for ((name, kept) in listOf(
            "आ".repeat(40) to "आ".repeat(2),
            "a".repeat(40) to "a".repeat(24),
            "a".repeat(23) + "आb" to "a".repeat(23),
            smile.repeat(3) to smile.repeat(2),
        )) {
            assertParses(kept, PairingProof.qrText(secret, name))
        }
    }

    @Test
    fun parseQrRejects() {
        val s = v.getString("secret")
        for (text in listOf(
            "",
            "hello",
            "pixe12:1:$s:PC",
            "pixe11:2:$s:PC",
            "pixe11:1:${s.take(30)}:PC",
            "pixe11:1:${s.uppercase()}:PC",
            prefix + "PC:x",
            prefix + "a b",
            prefix + "a+b",
            prefix + "%2",
            prefix + "%FF",
            prefix + "%41",
            prefix + "%2a",
            prefix + "a".repeat(25),
            prefix + "a".repeat(100_000),
            prefix + "PC\n",
            prefix + "आ",
            prefix + "\uD800",
        )) {
            assertNull(text, PairingProof.parseQr(text))
        }
    }

    @Test
    fun wrongInputThrows() {
        for (call in listOf<() -> Any>(
            { PairingProof.proof(secret.copyOf(15), "pc", f, np, nh) },
            { PairingProof.proof(secret, "tv", f, np, nh) },
            { PairingProof.proof(secret, "pc", f.copyOf(31), np, nh) },
            { PairingProof.proof(secret, "pc", f, np.copyOf(33), nh) },
            { PairingProof.proof(secret, "pc", f, np, ByteArray(0)) },
            { PairingProof.commit(nh.copyOf(31)) },
            { PairingProof.digits(f.copyOf(31), np, nh) },
            { PairingProof.digits(f, np.copyOf(31), nh) },
            { PairingProof.digits(f, np, nh.copyOf(31)) },
            { PairingProof.qrText(secret.copyOf(15), "PC") },
        )) {
            assertThrows(IllegalArgumentException::class.java) { call() }
        }
    }
}
