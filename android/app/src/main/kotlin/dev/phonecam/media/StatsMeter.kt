package dev.phonecam.media

/**
 * Measured output rate over a sliding 1 s window: frames in (now - 1 s, now] and their bytes.
 * [onFrame] is called from the encoder output thread, [snapshot] from the control thread.
 * During the first second the figures ramp up (the window is not yet full).
 */
class StatsMeter {
    private val times = ArrayDeque<Long>()
    private val sizes = ArrayDeque<Int>()
    private var bytes = 0L

    @Synchronized
    fun onFrame(bytes: Int, nowNs: Long) {
        times.addLast(nowNs)
        sizes.addLast(bytes)
        this.bytes += bytes
        evict(nowNs)   // bounds memory even if snapshot is never called
    }

    /** (frames per second, kbit/s) over the last second ending at [nowNs]. */
    @Synchronized
    fun snapshot(nowNs: Long): Pair<Float, Int> {
        evict(nowNs)
        return times.size.toFloat() to (bytes * 8 / 1000).toInt()
    }

    private fun evict(nowNs: Long) {
        while (times.isNotEmpty() && times.first() <= nowNs - WINDOW_NS) {
            times.removeFirst()
            bytes -= sizes.removeFirst()
        }
    }

    private companion object {
        const val WINDOW_NS = 1_000_000_000L
    }
}
