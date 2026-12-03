package dev.phonecam

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/** One use of the phone by the PC: when it started (wall clock), how long, and what was sent. */
data class UsageSession(val startMs: Long, val durationMs: Long, val camera: Boolean, val mic: Boolean) {
    val kind: String get() = if (camera && mic) "Camera + mic" else if (camera) "Camera" else "Mic"
}

/**
 * Usage timer (card 02): a session runs while a PC gets the camera, the mic or both, and ends when
 * neither is sent. Sessions under [MIN_MS] are not logged; the newest [MAX] are kept, newest first.
 * [now] is a monotonic clock for durations, [wallNow] stamps the start. Main thread only.
 */
class UsageLog(
    history: List<UsageSession> = emptyList(),
    private val now: () -> Long,
    private val wallNow: () -> Long,
) {
    val history: MutableList<UsageSession> = history.take(MAX).toMutableList()
    private var startedAt: Long? = null
    private var startWall = 0L
    var camera = false
        private set
    var mic = false
        private set
    private var usedCamera = false
    private var usedMic = false

    val running: Boolean get() = startedAt != null
    fun elapsedMs(): Long = startedAt?.let { now() - it } ?: 0L

    /** The current state; returns the session it ended, if any. */
    fun update(camera: Boolean, mic: Boolean): UsageSession? {
        this.camera = camera
        this.mic = mic
        if (!camera && !mic) return stop()
        if (startedAt == null) {
            startedAt = now()
            startWall = wallNow()
            usedCamera = false
            usedMic = false
        }
        usedCamera = usedCamera || camera
        usedMic = usedMic || mic
        return null
    }

    fun stop(): UsageSession? {
        camera = false
        mic = false
        val start = startedAt ?: return null
        startedAt = null
        val ms = now() - start
        if (ms < MIN_MS) return null
        val s = UsageSession(startWall, ms, usedCamera, usedMic)
        history.add(0, s)
        while (history.size > MAX) history.removeAt(history.size - 1)
        return s
    }

    companion object {
        const val MAX = 100
        const val MIN_MS = 1000L

        fun toJson(history: List<UsageSession>): String = JSONArray().also { arr ->
            history.take(MAX).forEach {
                arr.put(JSONObject().put("start", it.startMs).put("ms", it.durationMs)
                    .put("camera", it.camera).put("mic", it.mic))
            }
        }.toString()

        /** Sessions from [toJson]; unreadable input gives an empty list, bad entries are skipped. */
        fun fromJson(text: String?): List<UsageSession> {
            val arr = try { JSONArray(text ?: return emptyList()) } catch (e: Exception) { return emptyList() }
            val out = ArrayList<UsageSession>()
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                if (!o.has("start") || !o.has("ms")) continue
                out.add(UsageSession(o.optLong("start"), o.optLong("ms"), o.optBoolean("camera"), o.optBoolean("mic")))
            }
            return out.take(MAX)
        }
    }
}

/** "0:07", "12:34", "1:02:03". */
fun formatDuration(ms: Long): String {
    val s = maxOf(0L, ms / 1000)
    val h = s / 3600
    val m = (s % 3600) / 60
    val sec = s % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, sec) else "%d:%02d".format(m, sec)
}

fun loadUsage(ctx: Context): List<UsageSession> = UsageLog.fromJson(prefs(ctx).getString(KEY_USAGE, null))

fun saveUsage(ctx: Context, history: List<UsageSession>) {
    prefs(ctx).edit().putString(KEY_USAGE, UsageLog.toJson(history)).apply()
}

private const val KEY_USAGE = "usage_history"
