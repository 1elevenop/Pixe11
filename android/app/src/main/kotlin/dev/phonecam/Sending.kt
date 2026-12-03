package dev.phonecam

import android.content.Context

/**
 * What the phone sends to the PC (card 02). Off really stops the work: no encoder and no camera for
 * [video], no recording for [audio]. At least one stays on; sending nothing is what Stop is for.
 */
data class Sending(val video: Boolean = true, val audio: Boolean = true) {
    /** This state with [video] / [audio] changed, or unchanged when that would switch both off. */
    fun with(video: Boolean = this.video, audio: Boolean = this.audio): Sending =
        if (!video && !audio) this else Sending(video, audio)
}

/** The persisted card 02 switches; both on by default (and if the stored pair is invalid). */
fun loadSending(ctx: Context): Sending {
    val p = prefs(ctx)
    return Sending().with(video = p.getBoolean(KEY_VIDEO, true), audio = p.getBoolean(KEY_AUDIO, true))
}

fun saveSending(ctx: Context, s: Sending) {
    prefs(ctx).edit().putBoolean(KEY_VIDEO, s.video).putBoolean(KEY_AUDIO, s.audio).apply()
}

private const val KEY_VIDEO = "send_video"
private const val KEY_AUDIO = "send_audio"
