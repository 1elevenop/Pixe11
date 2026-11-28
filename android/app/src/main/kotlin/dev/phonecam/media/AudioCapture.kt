package dev.phonecam.media

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.NoiseSuppressor
import android.os.Process
import android.os.SystemClock

/**
 * Microphone capture: 48 kHz mono s16le in exact 960-byte (10 ms) chunks delivered to [sink] from a
 * private thread. The caller must hold RECORD_AUDIO.
 *
 * pts: [SystemClock.elapsedRealtimeNanos] / 1000 at the first read (minus that chunk's duration), then
 * +10 000 us per chunk. That is the CLOCK_BOOTTIME base the camera uses for its REALTIME timestamp
 * source, i.e. the same base as VIDEO pts, and it stays monotonic with no jitter-induced drift.
 *
 * [setEnabled] false keeps recording but sends zero chunks (steady cadence, instant un-mute).
 * start/stop are called from one thread (the service's control thread).
 */
class AudioCapture(
    private val sink: (ptsUs: Long, pcm: ByteArray) -> Unit,
    private val log: (String) -> Unit = {},
) {
    @Volatile private var enabled = true
    @Volatile private var running = false
    @Volatile private var chunker: PcmChunker? = null
    private var thread: Thread? = null
    private var record: AudioRecord? = null
    private val effects = mutableListOf<AudioEffect>()

    fun setEnabled(on: Boolean) {
        enabled = on
        chunker?.enabled = on
    }

    @SuppressLint("MissingPermission")   // checked by the caller
    fun start(noiseSuppress: Boolean = true): Boolean {
        if (thread != null) return true
        val rec = create(MediaRecorder.AudioSource.VOICE_COMMUNICATION)
            ?: create(MediaRecorder.AudioSource.MIC)?.also { log("audio: VOICE_COMMUNICATION unavailable, using MIC") }
        if (rec == null) {
            log("audio: AudioRecord init failed; no mic")
            return false
        }
        if (noiseSuppress) attachEffects(rec.audioSessionId)
        try {
            rec.startRecording()
        } catch (e: Exception) {
            log("audio: startRecording failed: $e")
            releaseAll(rec)
            return false
        }
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
            log("audio: mic busy (state ${rec.recordingState})")
            releaseAll(rec)
            return false
        }
        record = rec
        running = true
        thread = Thread({ loop(rec) }, "phonecam-audio").also { it.start() }
        log("audio: capturing (session ${rec.audioSessionId}, effects ${effects.map { it.descriptor.name }})")
        return true
    }

    fun stop() {
        val t = thread ?: return
        running = false
        try { record?.stop() } catch (_: Exception) {}   // unblocks a pending read
        t.join(2000)
        if (t.isAlive) log("audio: capture thread did not exit")
        releaseAll(record)
        thread = null
        record = null
        chunker = null
        log("audio: stopped")
    }

    private fun create(source: Int): AudioRecord? {
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (min <= 0) return null
        return try {
            val r = AudioRecord(
                source, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                maxOf(min * 2, 9600),
            )
            if (r.state == AudioRecord.STATE_INITIALIZED) r else { r.release(); null }
        } catch (e: Exception) {
            log("audio: AudioRecord($source) failed: $e")
            null
        }
    }

    private fun attachEffects(session: Int) {
        try {
            if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(session)?.let { it.enabled = true; effects += it }
            if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(session)?.let { it.enabled = true; effects += it }
        } catch (e: Exception) {
            log("audio: effects failed: $e")
        }
    }

    private fun releaseAll(rec: AudioRecord?) {
        effects.forEach { try { it.release() } catch (_: Exception) {} }
        effects.clear()
        try { rec?.release() } catch (_: Exception) {}
    }

    private fun loop(rec: AudioRecord) {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        val buf = ByteArray(PcmChunker.CHUNK_BYTES)
        var c: PcmChunker? = null
        while (running) {
            var got = 0
            while (got < buf.size && running) {
                val n = rec.read(buf, got, buf.size - got)
                if (n <= 0) {
                    if (running) log("audio: read returned $n")
                    return
                }
                got += n
            }
            if (got < buf.size) return
            if (c == null) {
                val start = SystemClock.elapsedRealtimeNanos() / 1000 - PcmChunker.CHUNK_US
                c = PcmChunker(start) { pts, pcm ->
                    try { sink(pts, pcm) } catch (t: Throwable) { log("audio: sink failed: $t") }
                }.also { it.enabled = enabled; chunker = it }
            }
            c.add(buf, got)
        }
    }

    private companion object {
        const val RATE = 48000
    }
}
