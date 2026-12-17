package dev.phonecam

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * A GitHub Release newer than this build, as the update card shows it. [apkSize] and [apkSha256] come from
 * the APK asset (GitHub's `size` and `digest`); 0 / "" when it gives none.
 */
data class Release(
    val version: String, val notes: String, val pageUrl: String, val apkUrl: String,
    val apkSize: Long = 0, val apkSha256: String = "",
) {
    fun toJson(): String = JSONObject()
        .put("version", version).put("notes", notes).put("pageUrl", pageUrl).put("apkUrl", apkUrl)
        .put("apkSize", apkSize).put("apkSha256", apkSha256).toString()

    companion object {
        fun fromJson(text: String?): Release? = try {
            if (text.isNullOrEmpty()) null else JSONObject(text).let {
                Release(it.getString("version"), it.getString("notes"), it.getString("pageUrl"), it.getString("apkUrl"),
                    it.optLong("apkSize", 0), it.optString("apkSha256", ""))
            }
        } catch (e: Exception) {
            null
        }
    }
}

/**
 * Update check, as on the PC (pc/phonecam/updates.py): GitHub's `releases/latest` of the public repo,
 * at most every [CHECK_EVERY_MS] (60 unauthenticated calls an hour per IP), quiet when offline. Drafts
 * and pre-releases are never "latest". The tag (`v0.3.0`) is the version; the app's own is versionName,
 * which the build reads from the repo's VERSION file.
 */
object UpdateCheck {
    const val REPO = "1elevenop/Pixe11"
    val API_URL: String = BuildConfig.UPDATE_URL.ifEmpty { "https://api.github.com/repos/$REPO/releases/latest" }
    const val RELEASES_URL = "https://github.com/$REPO/releases/latest"
    const val APK_ASSET = "Pixe11-android.apk"
    const val CHECK_EVERY_MS = 6 * 3600 * 1000L

    private val VERSION = Regex("""v?(\d+)(?:\.(\d+))?(?:\.(\d+))?""")

    /** `v0.3.0`, `0.3` or `1` as [major, minor, patch]; null for anything else (`v1.0-beta`). */
    fun parseVersion(text: String): List<Int>? =
        VERSION.matchEntire(text.trim())?.groupValues?.drop(1)?.map { if (it.isEmpty()) 0 else it.toInt() }

    fun isNewer(remote: String, local: String): Boolean {
        val r = parseVersion(remote) ?: return false
        val l = parseVersion(local) ?: return false
        for (i in 0 until 3) if (r[i] != l[i]) return r[i] > l[i]
        return false
    }

    /** The API's release JSON as a [Release]; null for a draft, pre-release or unversioned tag. */
    fun releaseFromApi(json: JSONObject): Release? {
        if (json.optBoolean("draft") || json.optBoolean("prerelease")) return null
        val tag = json.optString("tag_name")
        if (parseVersion(tag) == null) return null
        val page = json.optString("html_url").ifEmpty { RELEASES_URL }
        var apk = page
        var size = 0L
        var sha = ""
        val assets = json.optJSONArray("assets")
        if (assets != null) for (i in 0 until assets.length()) {
            val a = assets.optJSONObject(i) ?: continue
            val url = a.optString("browser_download_url")
            if (a.optString("name") != APK_ASSET || url.isEmpty()) continue
            apk = url
            size = a.optLong("size", 0)
            sha = Regex("""sha256:([0-9a-fA-F]{64})""").matchEntire(a.optString("digest"))?.groupValues?.get(1)
                ?.lowercase() ?: ""
        }
        val notes = if (json.isNull("body")) "" else json.optString("body")
        return Release(tag.trim().removePrefix("v"), notes, page, apk, size, sha)
    }

    /** Markdown release notes as plain text for a dialog: headings, bullets and emphasis tidied. */
    fun plainNotes(markdown: String): String = markdown.lines().joinToString("\n") { line ->
        line.replace(Regex("""^#{1,6}\s*"""), "")
            .replace(Regex("""^(\s*)[-*]\s+"""), "$1• ")
            .replace(Regex("""\*\*(.+?)\*\*"""), "$1")
            .replace(Regex("""\[(.+?)]\((.+?)\)"""), "$1 ($2)")
    }.trim()

    /** One request. Throws on network or HTTP errors. Not on the main thread. */
    fun fetchLatest(localVersion: String): Release? {
        val conn = URL(API_URL).openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 10_000
            conn.readTimeout = 10_000
            conn.setRequestProperty("Accept", "application/vnd.github+json")
            conn.setRequestProperty("User-Agent", "Pixe11-Android/$localVersion")
            conn.setRequestProperty("X-GitHub-Api-Version", "2022-11-28")
            if (conn.responseCode != 200) throw java.io.IOException("HTTP ${conn.responseCode}")
            val body = conn.inputStream.bufferedReader().use { it.readText() }
            return releaseFromApi(JSONObject(body))
        } finally {
            conn.disconnect()
        }
    }

    // -- saved state: last check time, last release seen, skipped version ------------------------

    private fun prefs(ctx: Context) = ctx.getSharedPreferences("updates", Context.MODE_PRIVATE)

    fun saved(ctx: Context): Release? = Release.fromJson(prefs(ctx).getString("latest", null))

    fun skipped(ctx: Context): String = prefs(ctx).getString("skipped", "") ?: ""

    fun skip(ctx: Context, version: String) = prefs(ctx).edit().putString("skipped", version).apply()

    /**
     * Checks GitHub on a worker thread unless it was asked within [CHECK_EVERY_MS], then calls [done]
     * on the main thread with the latest release (or the saved one when not asked / offline).
     */
    fun check(ctx: Context, localVersion: String, done: (Release?) -> Unit) {
        val app = ctx.applicationContext
        val p = prefs(app)
        val now = System.currentTimeMillis()
        val last = p.getLong("lastCheck", 0L)
        if (BuildConfig.UPDATE_URL.isEmpty() && now - last in 0 until CHECK_EVERY_MS) {   // a test build always asks
            done(saved(app))
            return
        }
        p.edit().putLong("lastCheck", now).apply()
        val main = Handler(Looper.getMainLooper())
        Thread({
            val result = try {
                fetchLatest(localVersion).also { p.edit().putString("latest", it?.toJson() ?: "").apply() }
            } catch (e: Exception) {
                saved(app)   // offline or rate-limited: keep showing what we knew
            }
            main.post { done(result) }
        }, "pixe11-update").start()
    }
}
