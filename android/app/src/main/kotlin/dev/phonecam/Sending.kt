package dev.phonecam

import android.content.Context

/**
 * What the phone sends to the PC (card 02). Off really stops the work: no encoder and no camera for
 * [video], no recording for [audio]. At least one stays on; sending nothing is what Stop is for.
 */
data class Sending(val video: Boolean = true, val audio: Boolean = false) {
    /** This state with [video] / [audio] changed, or unchanged when that would switch both off. */
    fun with(video: Boolean = this.video, audio: Boolean = this.audio): Sending =
        if (!video && !audio) this else Sending(video, audio)
}

/**
 * The persisted card 02 switches. Camera on and the mic off on a new install (saves battery, and the mic
 * permission is asked only when it is switched on); an install from before 0.4, which sent the mic by
 * default and never stored the choice, keeps it on.
 */
fun loadSending(ctx: Context): Sending {
    val p = prefs(ctx)
    val audio = p.getBoolean(KEY_AUDIO, defaultAudio(freshInstall(ctx)))
    return Sending().with(video = p.getBoolean(KEY_VIDEO, true), audio = audio)
}

/** The mic's default when nothing is stored: off on a new install, on for an install updated from before. */
fun defaultAudio(freshInstall: Boolean): Boolean = !freshInstall

/** True when the app has never been updated over an earlier version (installed and last updated at once). */
private fun freshInstall(ctx: Context): Boolean = try {
    val info = ctx.packageManager.getPackageInfo(ctx.packageName, 0)
    info.firstInstallTime == info.lastUpdateTime
} catch (e: Exception) {
    true
}

fun saveSending(ctx: Context, s: Sending) {
    prefs(ctx).edit().putBoolean(KEY_VIDEO, s.video).putBoolean(KEY_AUDIO, s.audio).apply()
}

private const val KEY_VIDEO = "send_video"
private const val KEY_AUDIO = "send_audio"
