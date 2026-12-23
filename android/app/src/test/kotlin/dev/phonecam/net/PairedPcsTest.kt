package dev.phonecam.net

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.security.MessageDigest

/** Keeps the text in memory; [works] false: the disk fails. */
internal class TestPcStorage(@Volatile var text: String? = null) : PcStorage {
    @Volatile var works = true
    @Volatile var saves = 0
    @Volatile var onSave: () -> Unit = {}
    override fun load() = text
    override fun save(text: String): Boolean {
        saves++
        onSave()
        if (works) this.text = text
        return works
    }
}

/** What is stored for one PC with this token, written by hand: it also pins the format. */
internal fun savedPc(id: String, token: ByteArray): String {
    val hash = MessageDigest.getInstance("SHA-256").digest(token).toHex()
    // The phone is the one of test-phone.p12.
    val keys = java.security.KeyStore.getInstance("PKCS12").apply {
        load(TestPcStorage::class.java.getResourceAsStream("/test-phone.p12"), "pixe11-test".toCharArray())
    }
    val phone = MessageDigest.getInstance("SHA-256").digest(keys.getCertificate("phone").encoded).toHex()
    return """{"phone":"$phone","pcs":[{"id":"$id","name":"Known","hash":"$hash","created":0,"used":0}]}"""
}

class PairedPcsTest {
    private val storage = TestPcStorage()
    private var now = 1_000_000L
    private val pcs = PairedPcs(storage) { now }

    private fun PairedPcs(storage: PcStorage, now: () -> Long) = PairedPcs(storage, {}, now)

    @Test fun aPcIsFoundByItsTokenOnly() {
        val a = pcs.add("Desk")
        val b = pcs.add("Desk")
        assertEquals(32, a.size)
        assertFalse(a.contentEquals(b))
        val (first, second) = pcs.list()
        assertNotEquals(first.id, second.id)
        assertEquals(first, pcs.find(a))
        assertEquals(second, pcs.find(b))
        assertNull(pcs.find(a.copyOf().also { it[0] = (it[0] + 1).toByte() }))
        assertNull(pcs.find(ByteArray(0)))
    }

    @Test fun itSurvivesARestart() {
        val token = pcs.add("Büro 1")
        val again = PairedPcs(storage) { now }
        assertEquals(pcs.list(), again.list())
        assertEquals("Büro 1", again.find(token)?.name)
        assertTrue(again.remove(again.list()[0].id))
        assertNull(PairedPcs(storage) { now }.find(token))
    }

    @Test fun onlyTheTokenHashIsStored() {
        val token = pcs.add("Desk")
        val pc = JSONObject(storage.text!!).getJSONArray("pcs").getJSONObject(0)
        assertEquals(MessageDigest.getInstance("SHA-256").digest(token).toHex(), pc.getString("hash"))
        assertEquals(setOf("id", "name", "hash", "created", "used"), pc.keys().asSequence().toSet())
        assertFalse(token.toHex() in storage.text!!)
        assertFalse(token.toHex().startsWith(pc.getString("id")))
    }

    @Test fun atMost20() {
        repeat(20) { pcs.add("PC $it") }
        assertTrue(pcs.full)
        try {
            pcs.add("one more")
            fail()
        } catch (_: TooManyPcsException) {
        }
        assertEquals(20, pcs.list().size)
        pcs.remove(pcs.list()[3].id)
        assertNotNull(pcs.find(pcs.add("one more")))
    }

    @Test fun aFailedWriteSavesNothing() {
        storage.works = false
        try {
            pcs.add("Desk")
            fail()
        } catch (_: IOException) {
        }
        assertTrue(pcs.list().isEmpty())
        storage.works = true
        pcs.add("Desk")
        storage.works = false
        assertFalse(pcs.remove(pcs.list()[0].id))
        assertTrue(pcs.list().isEmpty())
    }

    @Test fun lastUsedIsSavedAtMostOnceAMinute() {
        val token = pcs.add("Desk")
        val before = storage.saves
        now += 59_999
        assertEquals(1_000_000L, pcs.find(token)?.lastUsed)
        assertEquals(before, storage.saves)
        now += 1
        assertEquals(1_060_000L, pcs.find(token)?.lastUsed)
        pcs.find(token)
        assertEquals(before + 1, storage.saves)
        assertEquals(1_060_000L, PairedPcs(storage) { now }.list()[0].lastUsed)
    }

    @Test fun removingTells() {
        pcs.add("Desk")
        val id = pcs.list()[0].id
        val told = mutableListOf<String>()
        pcs.onRemoved = { told.add(it); assertFalse(pcs.contains(it)) }
        pcs.remove("other")
        assertTrue(told.isEmpty())
        pcs.remove(id)
        assertEquals(listOf(id), told)
    }

    @Test fun anotherPhoneKeyRemovesAll() {
        val one = ByteArray(32) { 1 }
        pcs.bindTo(one)
        val token = pcs.add("Desk")
        pcs.bindTo(one)
        val again = PairedPcs(storage) { now }
        again.bindTo(one)
        assertNotNull(again.find(token))
        again.bindTo(ByteArray(32) { 2 })
        assertNull(again.find(token))
        assertTrue(PairedPcs(storage) { now }.list().isEmpty())
    }

    @Test fun aDamagedListStartsNew() {
        val good = savedPc("known", ByteArray(32))
        for (text in listOf("", "nonsense", "{}", good.dropLast(5), good.replace("\"hash\":\"", "\"hash\":\"x"))) {
            val list = PairedPcs(TestPcStorage(text)) { now }
            assertTrue(text, list.list().isEmpty())
            assertNotNull(list.find(list.add("Desk")))
        }
        assertEquals("known", PairedPcs(TestPcStorage(good)) { now }.find(ByteArray(32))?.id)
    }

    @Test fun namesAreCleaned() {
        fun clean(name: String) = PairedPcs.cleanName(name)
        assertEquals("Desk PC", clean("  Desk\u0000\r\n\u001b\u0085 PC\t "))
        assertEquals("abcdef", clean("a\u202Eb\u2066c\u200Fd\u061Ce\u2028\uFEFFf"))
        assertEquals("क्‍ष", clean("क्‍ष"))   // with a joiner
        assertEquals("a", clean("a\uD83D"))   // half a character
        assertEquals("PC", clean("\u202E \n"))
        assertEquals("x".repeat(60), clean("x".repeat(500)))
        assertEquals("x".repeat(59), clean("x".repeat(59) + "\uD83D\uDE00"))   // not cut in two
        pcs.add("De\u202Esk\n")
        assertEquals("Desk", pcs.list()[0].name)
    }
}
