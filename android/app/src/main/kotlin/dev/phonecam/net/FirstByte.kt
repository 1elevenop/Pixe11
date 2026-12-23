package dev.phonecam.net

import android.os.Build
import android.os.ParcelFileDescriptor
import android.system.Os
import android.system.OsConstants
import android.system.StructPollfd
import java.io.IOException
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap

/** Looks at the first byte a client sent without taking it: TLS then reads it from the socket itself. */
interface FirstByte {
    /** Waits for the first byte (0..255); -1 when the client closed first. Throws once [s] is closed here. */
    fun peek(s: Socket): Int

    /**
     * The connection is over: lets go of what [peek] kept for it. Only once [s] is closed and no thread uses it
     * any more: a late write could otherwise reach a new connection that got the same descriptor number.
     */
    fun release(s: Socket) {}
}

/**
 * MSG_PEEK on the socket's descriptor. Before Android 10 `fromSocket` shares the socket's own descriptor:
 * closing it, or its finalizer, closes the socket. So it is kept here until [release]. From Android 10 it is
 * a copy, closed at once.
 */
class SocketFirstByte : FirstByte {
    private val shared = ConcurrentHashMap<Socket, ParcelFileDescriptor>()

    override fun peek(s: Socket): Int {
        val descriptor = ParcelFileDescriptor.fromSocket(s) ?: throw IOException("socket closed")
        val copy = Build.VERSION.SDK_INT >= 29
        if (!copy) shared[s] = descriptor
        try {
            val poll = StructPollfd().apply {
                fd = descriptor.fileDescriptor
                events = OsConstants.POLLIN.toShort()
            }
            // In short steps: closing the socket does not wake a poll on a copy of its descriptor.
            while (Os.poll(arrayOf(poll), POLL_MS) == 0) if (s.isClosed) throw IOException("socket closed")
            val byte = ByteArray(1)
            val n = Os.recvfrom(descriptor.fileDescriptor, byte, 0, 1, OsConstants.MSG_PEEK, null)
            return if (n <= 0) -1 else byte[0].toInt() and 0xFF
        } finally {
            if (copy) descriptor.close()
        }
    }

    override fun release(s: Socket) {
        try { shared.remove(s)?.close() } catch (_: IOException) {}
    }

    private companion object {
        const val POLL_MS = 100
    }
}
