package dev.phonecam.media

/**
 * Re-slices arbitrary-sized PCM reads into exact [CHUNK_BYTES] chunks (10 ms of 48 kHz s16le mono)
 * stamped from [startPtsUs] in steps of [CHUNK_US]. While [enabled] is false each chunk is replaced
 * by zeros, so timing and packet rate stay identical. Single-threaded except [enabled].
 */
class PcmChunker(startPtsUs: Long, private val emit: (ptsUs: Long, pcm: ByteArray) -> Unit) {
    @Volatile var enabled = true

    private val pending = ByteArray(CHUNK_BYTES)
    private var fill = 0
    private var nextPts = startPtsUs

    fun add(buf: ByteArray, len: Int) {
        var off = 0
        while (off < len) {
            val n = minOf(CHUNK_BYTES - fill, len - off)
            System.arraycopy(buf, off, pending, fill, n)
            fill += n
            off += n
            if (fill == CHUNK_BYTES) {
                emit(nextPts, if (enabled) pending.copyOf() else ByteArray(CHUNK_BYTES))
                nextPts += CHUNK_US
                fill = 0
            }
        }
    }

    companion object {
        const val CHUNK_BYTES = 960
        const val CHUNK_US = 10_000L
    }
}
