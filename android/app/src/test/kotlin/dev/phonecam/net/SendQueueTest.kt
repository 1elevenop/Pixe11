package dev.phonecam.net

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

class SendQueueTest {
    private var now = 0L
    private val needKey = intArrayOf(0)
    private val dead = intArrayOf(0)

    private fun queue(maxAgeMs: Long = 200, maxBytes: Int = 4 shl 20) =
        SendQueue(maxAgeMs, maxBytes) { now }.also { it.onNeedKeyframe = { needKey[0]++ }; it.onDead = { dead[0]++ } }

    private fun f(tag: Int, size: Int = 1) = ByteArray(size) { tag.toByte() }

    @Test(timeout = 5000)
    fun dropsToNextKeyframeWhenQueueStale() {
        val q = queue()
        q.offerVideo(true, f(1))   // K1
        q.offerVideo(false, f(2))  // P
        q.offerVideo(false, f(3))  // P
        assertArrayEquals(f(1), q.take())   // K1 is sent before things go stale
        now += 300
        q.offerVideo(false, f(4))  // oldest queued video is stale: drops queued P, P and itself
        q.offerVideo(false, f(5))  // discarded while waiting for a keyframe
        q.offerVideo(true, f(6))   // K2 resumes
        assertArrayEquals(f(6), q.take())
        assertEquals(1, needKey[0])
        assertEquals(0, q.size())
    }

    @Test(timeout = 5000)
    fun staleQueueDropsEveryQueuedVideoFrameIncludingOldKeyframe() {
        val q = queue()
        q.offerVideo(true, f(1))
        q.offerVideo(false, f(2))
        now += 300
        q.offerVideo(false, f(3))
        q.offerVideo(true, f(4))
        assertArrayEquals(f(4), q.take())
        assertEquals(0, q.size())
        assertEquals(1, needKey[0])
    }

    @Test(timeout = 5000)
    fun audioNeverDropped() {
        val q = queue()
        q.offerVideo(true, f(1))
        q.offerOther(f(10))
        q.offerVideo(false, f(2))
        q.offerOther(f(11))
        now += 300
        q.offerVideo(false, f(3))   // triggers drop of video only
        q.offerOther(f(12))
        q.offerVideo(true, f(4))
        val got = List(4) { q.take()!![0].toInt() }
        assertEquals(listOf(10, 11, 12, 4), got)
    }

    @Test(timeout = 5000)
    fun dropsWhenOverMaxBytes() {
        val q = queue(maxBytes = 100)
        q.offerVideo(true, f(1, 60))
        q.offerVideo(false, f(2, 30))   // 90 queued, fine
        q.offerVideo(false, f(3, 30))   // would exceed 100 -> drop, wait for key
        q.offerVideo(false, f(4, 1))
        assertEquals(0, q.size())
        assertEquals(1, needKey[0])
        q.offerVideo(true, f(5, 10))
        assertArrayEquals(f(5, 10), q.take())
    }

    @Test(timeout = 5000)
    fun needKeyframeFiresOncePerDropEpisode() {
        val q = queue()
        q.offerVideo(true, f(1))
        now += 300
        repeat(5) { q.offerVideo(false, f(2)) }
        assertEquals(1, needKey[0])
    }

    @Test(timeout = 5000)
    fun waitForKeyframeDiscardsDeltaFramesWithoutCallback() {
        val q = queue()
        q.waitForKeyframe()
        q.offerVideo(false, f(1))
        q.offerVideo(true, f(2))
        q.offerVideo(false, f(3))
        assertArrayEquals(f(2), q.take())
        assertArrayEquals(f(3), q.take())
        assertEquals(0, needKey[0])
    }

    @Test(timeout = 5000)
    fun takeBlocksUntilOffered() {
        val q = queue()
        val result = AtomicReference<ByteArray?>()
        val started = CountDownLatch(1)
        val t = Thread { started.countDown(); result.set(q.take()) }.also { it.start() }
        started.await()
        Thread.sleep(50)
        assertTrue(t.isAlive)
        q.offerOther(f(7))
        t.join(2000)
        assertArrayEquals(f(7), result.get())
    }

    @Test(timeout = 5000)
    fun takeIsInterruptible() {
        val q = queue()
        val interrupted = CountDownLatch(1)
        val t = Thread {
            try { q.take() } catch (_: InterruptedException) { interrupted.countDown() }
        }.also { it.start() }
        Thread.sleep(50)
        t.interrupt()
        assertTrue(interrupted.await(2, TimeUnit.SECONDS))
    }

    @Test(timeout = 5000)
    fun closeWakesTakeWithNullAndDropsOffers() {
        val q = queue()
        val result = AtomicReference<ByteArray?>(f(9))
        val t = Thread { result.set(q.take()) }.also { it.start() }
        Thread.sleep(50)
        q.close()
        t.join(2000)
        assertNull(result.get())
        q.offerOther(f(1))
        assertNull(q.take())
    }

    @Test(timeout = 5000)
    fun clearEmptiesQueue() {
        val q = queue()
        q.offerOther(f(1))
        q.offerVideo(true, f(2))
        q.clear()
        assertEquals(0, q.size())
    }

    @Test(timeout = 5000)
    fun deadWhenOldestFrameOfAnyKindExceedsDeadAfter() {
        val q = queue()
        q.offerOther(f(1))
        now += 3000
        q.offerOther(f(2))          // exactly 3000 ms: still alive
        assertEquals(0, dead[0])
        now += 1
        q.offerOther(f(3))          // 3001 ms: dead
        assertEquals(1, dead[0])
        q.offerOther(f(4))
        q.offerVideo(true, f(5))
        assertEquals(1, dead[0])    // fires once
    }

    @Test(timeout = 5000)
    fun deadCheckAlsoRunsOnVideoOffers() {
        val q = queue()
        q.offerOther(f(1))
        now += 3001
        q.offerVideo(true, f(2))
        assertEquals(1, dead[0])
    }

    @Test(timeout = 5000)
    fun drainedQueueIsNeverDead() {
        val q = queue()
        q.offerOther(f(1))
        q.take()
        now += 10_000
        q.offerOther(f(2))
        assertEquals(0, dead[0])
    }
}
