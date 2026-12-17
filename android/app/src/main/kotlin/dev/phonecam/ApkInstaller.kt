package dev.phonecam

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.os.Build
import android.widget.Toast
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean

/**
 * One-click phone update: download the release APK, check it, hand it to PackageInstaller.
 *
 * The APK must come from GitHub over https, match GitHub's size and SHA-256, be this app (same package,
 * same signing certificate) and be newer. Android then asks the user to confirm ([InstallResultReceiver]
 * starts that screen); the first time it also needs "Install unknown apps" allowed for Pixe11
 * ([canInstall]). Installing replaces the app, which ends a running stream.
 */
object ApkInstaller {
    val TRUSTED_HOSTS = setOf("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
    private const val ACTION_RESULT = "dev.phonecam.INSTALL_RESULT"

    class UpdateException(message: String) : IOException(message)

    /** https from GitHub; a test build (BuildConfig.UPDATE_URL) also trusts its test server's host. */
    fun trustedUrl(url: String, testServer: String = BuildConfig.UPDATE_URL): Boolean = try {
        val u = URL(url)
        (u.protocol == "https" && u.host in TRUSTED_HOSTS) || (testServer.isNotEmpty() && u.host == URL(testServer).host)
    } catch (e: Exception) {
        false
    }

    fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }

    fun canInstall(ctx: Context): Boolean = ctx.packageManager.canRequestPackageInstalls()

    /** Downloads to the cache and checks size and hash; [progress] gets (bytes so far, total). Worker thread. */
    fun download(ctx: Context, release: Release, cancel: AtomicBoolean, progress: (Long, Long) -> Unit): File {
        if (!trustedUrl(release.apkUrl) || !release.apkUrl.endsWith(".apk"))
            throw UpdateException("this release has no APK from GitHub")
        val dir = File(ctx.cacheDir, "updates").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }   // an older or broken download
        val file = File(dir, "Pixe11-${release.version}.apk")
        val digest = MessageDigest.getInstance("SHA-256")
        var done = 0L
        val conn = URL(release.apkUrl).openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 15_000
            conn.readTimeout = 30_000
            conn.instanceFollowRedirects = true
            if (conn.responseCode != 200) throw IOException("HTTP ${conn.responseCode}")
            if (!trustedUrl(conn.url.toString())) throw UpdateException("the download was sent to ${conn.url.host}")
            val total = if (release.apkSize > 0) release.apkSize else conn.contentLengthLong
            conn.inputStream.use { input ->
                file.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        if (cancel.get()) throw UpdateException("cancelled")
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        digest.update(buf, 0, n)
                        done += n
                        progress(done, total)
                    }
                }
            }
        } catch (e: Exception) {
            file.delete()
            throw e
        } finally {
            conn.disconnect()
        }
        if (release.apkSize > 0 && done != release.apkSize) {
            file.delete()
            throw UpdateException("the download is $done bytes, GitHub says ${release.apkSize}")
        }
        if (release.apkSha256.isNotEmpty() && hex(digest.digest()) != release.apkSha256) {
            file.delete()
            throw UpdateException("the download doesn't match GitHub's checksum")
        }
        return file
    }

    /** Null when [apk] is a newer build of this app signed by the same key, else why not. */
    fun check(ctx: Context, apk: File): String? {
        val pm = ctx.packageManager
        val flags = PackageManager.GET_SIGNING_CERTIFICATES
        val archive = pm.getPackageArchiveInfo(apk.path, flags) ?: return "the file isn't an Android app"
        if (archive.packageName != ctx.packageName) return "it is another app (${archive.packageName})"
        val installed = pm.getPackageInfo(ctx.packageName, flags)
        if (archive.longVersionCode <= installed.longVersionCode) return "it isn't newer than this one"
        if (signers(archive).isEmpty() || signers(archive) != signers(installed))
            return "it is signed with another key (a debug build? Uninstall it first, then install the release APK)"
        return null
    }

    private fun signers(info: PackageInfo): Set<String> {
        val si = info.signingInfo ?: return emptySet()
        val certs = if (si.hasMultipleSigners()) si.apkContentsSigners else si.signingCertificateHistory
        return certs.orEmpty().map { hex(MessageDigest.getInstance("SHA-256").digest(it.toByteArray())) }.toSet()
    }

    /** Hands the APK to PackageInstaller; Android shows its confirm screen through [InstallResultReceiver]. */
    fun install(ctx: Context, apk: File) {
        val installer = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(ctx.packageName)
            if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        installer.openSession(id).use { session ->
            session.openWrite("pixe11.apk", 0, apk.length()).use { out ->
                apk.inputStream().use { it.copyTo(out) }
                session.fsync(out)
            }
            val intent = Intent(ctx, InstallResultReceiver::class.java).setAction(ACTION_RESULT)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            session.commit(PendingIntent.getBroadcast(ctx, id, intent, flags).intentSender)
        }
    }
}

/** PackageInstaller's answer: start Android's confirm screen, or say why it failed. */
class InstallResultReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        when (val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                else intent.getParcelableExtra(Intent.EXTRA_INTENT)
                confirm?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)?.let { ctx.startActivity(it) }
            }
            PackageInstaller.STATUS_SUCCESS -> Unit   // the new version is installed; this process ends
            PackageInstaller.STATUS_FAILURE_ABORTED -> Unit   // the user said no
            else -> {
                val why = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "status $status"
                Toast.makeText(ctx, "Pixe11 update failed: $why", Toast.LENGTH_LONG).show()
            }
        }
    }
}
