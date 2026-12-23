package dev.phonecam.net

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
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

    private fun objects(key: String) =
        v.getJSONArray(key).let { a -> List(a.length()) { a.getJSONObject(it) } }

    @Test
    fun extraDigitsMatch() {
        // These keep leading zeros. The first hash starts with a byte >= 0x80, so it also
        // checks that the hash is read unsigned.
        val cases = objects("extra_digits")
        assertTrue(cases.isNotEmpty())
        for (case in cases) {
            assertEquals(case.getString("digits"), PairingProof.digits(f, np, hex(case.getString("nh"))))
        }
    }

    /** Percent encoding, and a long name cut between characters. */
    @Test
    fun namesMatch() {
        val cases = objects("names")
        assertTrue(cases.isNotEmpty())
        for (case in cases) {
            val qr = case.getString("qr")
            assertEquals(qr, PairingProof.qrText(secret, case.getString("name")))
            assertParses(case.getString("read_back"), qr)
        }
    }

    @Test
    fun parseQrRejects() {
        val rejected = v.getJSONArray("rejected")
        assertTrue(rejected.length() > 0)
        // The long text is built here; it is too big for the vector file.
        val texts = List(rejected.length()) { rejected.getString(it) } + (prefix + "a".repeat(100_000))
        for (text in texts) {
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
