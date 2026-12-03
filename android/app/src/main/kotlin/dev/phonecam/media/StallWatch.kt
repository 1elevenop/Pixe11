package dev.phonecam.media

/**
 * Notices an encoder that silently stops producing output. Seen on a Redmi Note 8 Pro (MediaTek):
 * its HEVC encoder sent one keyframe, then nothing, with no onError, so nothing else would ever
 * switch it out. One watch per encoder session; times are ms from one monotonic clock.
 *
 * Thread-safe: [frame] is called on the encoder output thread, [stalled] on the control thread.
 */
class StallWatch(startedMs: Long, private val limitMs: Long = LIMIT_MS) {
    @Volatile private var lastMs = startedMs

    /** The encoder produced an access unit at [nowMs]. */
    fun frame(nowMs: Long) {
        lastMs = nowMs
    }

    /** True when neither the start nor the last frame is within [limitMs] of [nowMs]. */
    fun stalled(nowMs: Long): Boolean = nowMs - lastMs > limitMs

    companion object {
        /** Long enough for a slow camera open (MediaTek HALs take ~0.7 s per binder call) and 1 fps. */
        const val LIMIT_MS = 4000L
    }
}
