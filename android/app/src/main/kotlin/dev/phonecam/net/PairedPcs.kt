package dev.phonecam.net

import android.annotation.SuppressLint
import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.security.MessageDigest
import java.security.SecureRandom
import kotlin.math.abs

/** A PC that was paired. [lastUsed]: wall-clock ms. */
data class PairedPc(val id: String, val name: String, val lastUsed: Long)

/** Where [PairedPcs] keeps its one text. */
interface PcStorage {
    fun load(): String?

    /** True once [text] is on the disk. */
    fun save(text: String): Boolean
}

/** In the app's SharedPreferences. */
class PrefsPcStorage(private val prefs: SharedPreferences) : PcStorage {
    override fun load(): String? = prefs.getString(KEY, null)

    @SuppressLint("ApplySharedPref")   // a removed PC must not come back after a stop of the process
    override fun save(text: String): Boolean = prefs.edit().putString(KEY, text).commit()

    private companion object {
        const val KEY = "paired_pcs"
    }
}

/** [PairedPcs.add]: there are [PairedPcs.MAX] PCs already. */
class TooManyPcsException : Exception("too many paired PCs")

/**
 * The PCs that may connect. Of each token only the SHA-256 is kept. The list belongs to one phone key: see
 * [bindTo]. Thread-safe; writes to the disk, so better not on the main thread.
 */
class PairedPcs(
    private val storage: PcStorage,
    private val log: (String) -> Unit = {},
    private val now: () -> Long = System::currentTimeMillis,
) {
    private class Entry(val id: String, val name: String, val hash: ByteArray, val created: Long, var lastUsed: Long,
                        var pending: Boolean = false) {
        fun pc() = PairedPc(id, name, lastUsed)
    }

    private val random = SecureRandom()
    private val entries = mutableListOf<Entry>()   // guarded by this
    private var phone: String? = null              // the fingerprint the PCs know, hex; guarded by this

    /** Called with the id after a PC was removed, on the thread that removed it. The server sets it. */
    @Volatile internal var onRemoved: (String) -> Unit = {}

    init {
        read()
    }

    val full: Boolean @Synchronized get() = entries.size >= MAX

    /**
     * Saves a new PC and returns its token, which is not kept. [pending]: nobody knows yet whether the PC has got
     * the token. Such a PC is not in [list], and is gone after a restart, until [confirm].
     * Throws [TooManyPcsException], or [IOException] when it could not be written; then nothing is saved.
     */
    @Synchronized
    fun add(name: String, pending: Boolean = false): ByteArray {
        if (full) throw TooManyPcsException()
        val token = ByteArray(TOKEN_BYTES).also(random::nextBytes)
        val time = now()
        val entry = Entry(ByteArray(ID_BYTES).also(random::nextBytes).toHex(), cleanName(name), sha256(token), time, time, pending)
        entries.add(entry)
        if (!save()) {
            entries.remove(entry)
            save()   // the failed write may still be in the memory of the preferences
            throw IOException("saving the PC failed")
        }
        return token
    }

    /** The PC with this token, now also marked as used; null when there is none. */
    @Synchronized
    fun find(token: ByteArray): PairedPc? {
        val hash = sha256(token)
        var found: Entry? = null
        for (e in entries) if (MessageDigest.isEqual(e.hash, hash)) found = e   // no early end: the time tells nothing
        if (found == null) return null
        val time = now()
        if (abs(time - found.lastUsed) >= USED_STEP_MS) {
            found.lastUsed = time
            if (!save()) log("saving when a PC was used failed")
        }
        return found.pc()
    }

    /** The PC came with its token: it has it. */
    @Synchronized
    fun confirm(id: String) {
        val entry = entries.find { it.id == id && it.pending } ?: return
        entry.pending = false
        if (!save()) log("saving that a PC has its token failed")
    }

    /** Removes the PC if it is still pending, and ends its connection. False: it is not pending (any more). */
    fun dropPending(id: String): Boolean {
        synchronized(this) {
            if (!entries.removeAll { it.id == id && it.pending }) return false
            if (!save()) log("saving after dropping a PC failed")   // a restart drops it too
        }
        onRemoved(id)
        return true
    }

    /** Removes a PC and ends its running stream. False: it could come back after a restart, the disk failed. */
    fun remove(id: String): Boolean {
        val saved = synchronized(this) {
            if (!entries.removeAll { it.id == id }) return true
            save()
        }
        if (!saved) log("saving after removing a PC failed")
        onRemoved(id)
        return saved
    }

    /** In the order of pairing. */
    @Synchronized
    fun list(): List<PairedPc> = entries.filter { !it.pending }.map { it.pc() }

    @Synchronized
    fun contains(id: String): Boolean = entries.any { it.id == id }

    /**
     * The phone's certificate hash. If it is not the one the PCs were paired with, they are all removed: none
     * would accept this phone. Compared here, so it also holds when the app stopped right after a new key.
     */
    @Synchronized
    fun bindTo(fingerprint: ByteArray) {
        val hex = fingerprint.toHex()
        if (hex == phone) return
        if (entries.isNotEmpty()) log("this phone has a new key: ${entries.size} paired PCs removed")
        entries.clear()
        phone = hex
        if (!save()) log("saving the list of PCs failed")
    }

    private fun read() {
        try {
            val json = JSONObject(storage.load() ?: return)
            phone = json.optString("phone").ifEmpty { null }
            val pcs = json.getJSONArray("pcs")
            for (i in 0 until pcs.length()) {
                val pc = pcs.getJSONObject(i)
                if (pc.optBoolean("pending")) continue
                val hash = hexBytes(pc.getString("hash"), HASH_BYTES) ?: throw IOException("bad hash")
                entries.add(Entry(pc.getString("id"), cleanName(pc.getString("name")), hash, pc.getLong("created"), pc.getLong("used")))
            }
        } catch (e: Exception) {
            log("the list of paired PCs is damaged, starting a new one: ${e.javaClass.simpleName}")
            entries.clear()
        }
    }

    private fun save(): Boolean {
        val pcs = JSONArray()
        for (e in entries) {
            pcs.put(
                JSONObject().put("id", e.id).put("name", e.name).put("hash", e.hash.toHex())
                    .put("created", e.created).put("used", e.lastUsed).also { if (e.pending) it.put("pending", true) }
            )
        }
        val json = JSONObject().put("pcs", pcs)
        phone?.let { json.put("phone", it) }
        return try { storage.save(json.toString()) } catch (e: Exception) { false }
    }

    companion object {
        const val MAX = 20
        const val MAX_NAME = 60
        private const val TOKEN_BYTES = 32
        private const val HASH_BYTES = 32
        private const val ID_BYTES = 8
        private const val USED_STEP_MS = 60_000L

        /**
         * A PC's name as it is stored and shown: without control characters and the invisible ones that change the
         * direction or hide text, at most [MAX_NAME] long. Hindi and Marathi need the two joiners, so they stay.
         */
        fun cleanName(name: String): String {
            val clean = StringBuilder()
            var i = 0
            while (i < name.length) {
                val c = name.codePointAt(i)
                i += Character.charCount(c)
                val drop = when (Character.getType(c).toByte()) {
                    Character.CONTROL, Character.SURROGATE, Character.LINE_SEPARATOR, Character.PARAGRAPH_SEPARATOR -> true
                    Character.FORMAT -> c != 0x200C && c != 0x200D
                    else -> false
                }
                if (drop) continue
                if (clean.length + Character.charCount(c) > MAX_NAME) break
                clean.appendCodePoint(c)
            }
            return clean.trim().toString().ifEmpty { "PC" }
        }

        private fun sha256(data: ByteArray) = MessageDigest.getInstance("SHA-256").digest(data)
    }
}

internal fun ByteArray.toHex(): String = joinToString("") { (it.toInt() and 0xff).toString(16).padStart(2, '0') }

/** [size] bytes from lowercase hex; null for anything else. */
internal fun hexBytes(hex: Any?, size: Int): ByteArray? {
    if (hex !is String || hex.length != size * 2 || !hex.all { it in '0'..'9' || it in 'a'..'f' }) return null
    return ByteArray(size) { hex.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
}
