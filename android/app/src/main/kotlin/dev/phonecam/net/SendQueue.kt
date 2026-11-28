package dev.phonecam.net

import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/**
 * Outgoing frame queue with a "drop to next keyframe" policy for video.
 *
 * Rule: when a video frame is offered and the oldest queued video frame is older than [maxAgeMs]
 * (measured with [clock] from the moment it was offered), or queued video would exceed [maxBytes],
 * every queued video frame is dropped. Non-key video frames are then discarded at offer time until
 * a keyframe arrives, and [onNeedKeyframe] fires once for the episode (not when the frame that
 * triggered the drop is itself a keyframe, since that keyframe resumes the stream). Audio and
 * control frames ([offerOther]) are never dropped.
 *
 * Dead connection: audio/control are unbounded, so if the oldest queued frame of ANY kind is older
 * than [deadAfterMs] when something is offered (the writer is stuck on a stalled socket), [onDead]
 * fires once, on the offering thread, outside the lock. The owner is expected to close the queue.
 *
 * [take] blocks, is interruptible (throws [InterruptedException]) and returns null once the queue
 * has been [close]d. After close all offers are ignored.
 *
 * Thread safety: all state is guarded by one lock; [onNeedKeyframe] is invoked outside the lock on
 * the offering thread, so it may call back into the queue.
 */
class SendQueue(
    private val maxAgeMs: Long = 200,
    private val maxBytes: Int = 4 shl 20,
    private val deadAfterMs: Long = 3000,
    private val clock: () -> Long,
) {
    @Volatile
    var onNeedKeyframe: () -> Unit = {}

    @Volatile
    var onDead: () -> Unit = {}

    private class Entry(val frame: ByteArray, val video: Boolean, val queuedAt: Long)

    private val lock = ReentrantLock()
    private val notEmpty = lock.newCondition()
    private val items = ArrayDeque<Entry>()
    private var videoBytes = 0
    private var awaitingKeyframe = false
    private var closed = false
    private var deadFired = false

    /** Caller holds the lock. True the first time the oldest queued frame is too old. */
    private fun checkDead(): Boolean {
        if (deadFired) return false
        val oldest = items.firstOrNull() ?: return false
        if (clock() - oldest.queuedAt <= deadAfterMs) return false
        deadFired = true
        return true
    }

    fun offerVideo(keyframe: Boolean, frame: ByteArray) {
        var needKeyframe = false
        var dead = false
        lock.withLock {
            if (closed) return
            dead = checkDead()
            if (awaitingKeyframe) {
                if (!keyframe) return
                awaitingKeyframe = false
            } else {
                val oldest = items.firstOrNull { it.video }
                val stale = oldest != null && clock() - oldest.queuedAt > maxAgeMs
                if (stale || (oldest != null && videoBytes + frame.size > maxBytes)) {
                    dropVideo()
                    if (!keyframe) {
                        awaitingKeyframe = true
                        needKeyframe = true
                    }
                }
            }
            if (!awaitingKeyframe) {
                items.addLast(Entry(frame, true, clock()))
                videoBytes += frame.size
                notEmpty.signal()
            }
        }
        if (needKeyframe) onNeedKeyframe()
        if (dead) onDead()
    }

    fun offerOther(frame: ByteArray) {
        val dead: Boolean
        lock.withLock {
            if (closed) return
            dead = checkDead()
            items.addLast(Entry(frame, false, clock()))
            notEmpty.signal()
        }
        if (dead) onDead()
    }

    /** Discards delta frames until the next keyframe, without firing [onNeedKeyframe]. */
    fun waitForKeyframe() {
        lock.withLock { awaitingKeyframe = true }
    }

    /** Blocks for the next frame. Returns null after [close]. */
    @Throws(InterruptedException::class)
    fun take(): ByteArray? {
        lock.lockInterruptibly()
        try {
            while (items.isEmpty() && !closed) notEmpty.await()
            if (closed) return null
            val e = items.removeFirst()
            if (e.video) videoBytes -= e.frame.size
            return e.frame
        } finally {
            lock.unlock()
        }
    }

    /** Empties the queue (all frame kinds). Keyframe-wait state is unchanged. */
    fun clear() {
        lock.withLock {
            items.clear()
            videoBytes = 0
        }
    }

    /** Wakes any blocked [take] (which returns null) and ignores all later offers. */
    fun close() {
        lock.withLock {
            closed = true
            items.clear()
            videoBytes = 0
            notEmpty.signalAll()
        }
    }

    fun size(): Int = lock.withLock { items.size }

    private fun dropVideo() {
        items.removeAll { it.video }
        videoBytes = 0
    }
}
