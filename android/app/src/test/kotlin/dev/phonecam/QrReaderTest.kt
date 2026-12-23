package dev.phonecam

import com.google.zxing.BinaryBitmap
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import dev.phonecam.net.PairingProof
import javax.imageio.ImageIO
import kotlin.random.Random
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class QrReaderTest {
    // Drawn by segno (error M, 4 modules of quiet zone, 8 px a module). The secret is made up.
    private val text = "pixe11:1:0123456789abcdeffedcba9876543210:TEST-PC"
    private val qr = load("qr-pixe11.png")
    private val reader = QrReader()

    private class Gray(val w: Int, val h: Int, val px: ByteArray) {
        operator fun get(x: Int, y: Int) = px[y * w + x].toInt() and 0xff

        fun map(f: (Int, Int) -> Int) = build(w, h, f)

        fun turned() = build(h, w) { x, y -> this[y, h - 1 - x] } // 90 degrees clockwise

        companion object {
            fun build(w: Int, h: Int, f: (Int, Int) -> Int) =
                Gray(w, h, ByteArray(w * h) { f(it % w, it / w).coerceIn(0, 255).toByte() })
        }
    }

    private fun load(name: String): Gray {
        val image = javaClass.classLoader!!.getResourceAsStream(name)!!.use { ImageIO.read(it) }
        return Gray.build(image.width, image.height) { x, y -> image.raster.getSample(x, y, 0) }
    }

    /** A grey camera frame with [code] at [left], [top]; in the middle by default. */
    private fun frame(
        w: Int,
        h: Int,
        code: Gray = qr,
        left: Int = (w - code.w) / 2,
        top: Int = (h - code.h) / 2,
    ) = Gray.build(w, h) { x, y ->
        if (x - left in 0 until code.w && y - top in 0 until code.h) code[x - left, y - top] else 128
    }

    private fun read(image: Gray) = reader.read(image.px, image.w, image.h, image.w)

    /** The frame in a buffer with [stride], random bytes in the padding, and a last row of [width] bytes only. */
    private fun padded(image: Gray, stride: Int): ByteArray {
        val y = Random(3).nextBytes(stride * (image.h - 1) + image.w)
        for (row in 0 until image.h) image.px.copyInto(y, row * stride, row * image.w, (row + 1) * image.w)
        return y
    }

    private fun noise(w: Int, h: Int) = Random(1).let { r -> Gray.build(w, h) { _, _ -> r.nextInt(256) } }

    @Test
    fun readsUprightAndTurned() {
        var image = frame(1280, 720)
        for (degrees in listOf(0, 90, 180, 270)) {
            assertEquals("turned $degrees", text, read(image))
            image = image.turned()
        }
    }

    @Test
    fun readsBlurredWithNoise() {
        val sharp = frame(1280, 720)
        val random = Random(2)
        val rough = sharp.map { x, y ->
            var sum = 0
            for (dy in -2..2) for (dx in -2..2) sum += sharp[(x + dx).coerceIn(0, sharp.w - 1), (y + dy).coerceIn(0, sharp.h - 1)]
            sum / 25 + random.nextInt(-25, 26)
        }
        assertEquals(text, read(rough))
    }

    @Test
    fun readsVeryLowContrastWithTheSecondBinarizer() {
        val sharp = frame(1280, 720)
        // 22 grey levels from black to white, and the surroundings as light as the code's white.
        val faint = sharp.map { x, y -> if (sharp[x, y] == 128) 132 else 110 + sharp[x, y] * 22 / 255 }
        val square = PlanarYUVLuminanceSource(faint.px, faint.w, faint.h, 280, 0, 720, 720, false)
        assertThrows(NotFoundException::class.java) { QRCodeReader().decode(BinaryBitmap(HybridBinarizer(square))) }
        assertEquals(text, read(faint))
    }

    @Test
    fun readsWithAStrideAndAShortLastRow() {
        // The code reaches the bottom of the frame, so the short last row is inside the crop.
        val image = frame(720, 720, top = 720 - qr.h)
        val y = padded(image, 832)
        assertEquals(text, reader.read(y, 720, 720, 832))
        assertNull(reader.read(y.copyOf(y.size - 1), 720, 720, 832))
        val wide = frame(1280, 720)
        assertEquals(text, reader.read(padded(wide, 1344), 1280, 720, 1344))
    }

    @Test
    fun readsSmallerAndPortraitFrames() {
        assertEquals(text, read(frame(640, 480)))
        assertEquals(text, read(frame(480, 640)))
        assertEquals(text, read(frame(720, 1280)))
    }

    @Test
    fun looksOnlyAtTheCentredSquare() {
        val small = Gray.build(qr.w / 2, qr.h / 2) { x, y -> qr[x * 2, y * 2] } // 164 px, 4 px a module
        assertEquals(text, read(frame(1280, 720, small)))
        assertNull(read(frame(1280, 720, small, left = 60)))
        assertNull(read(frame(1280, 720, small, left = 1280 - 60 - small.w)))
        assertNull(read(frame(720, 1280, small, top = 60)))
        // Inside the 1080 square of a large frame, but outside the 720 one.
        assertEquals(text, read(frame(1920, 1080, small)))
        assertNull(read(frame(1920, 1080, small, left = 430)))
        assertNull(read(frame(1920, 1080, small, top = 10)))
    }

    @Test
    fun nullForNoiseAndBlack() {
        assertNull(read(noise(1280, 720)))
        assertNull(read(Gray(1280, 720, ByteArray(1280 * 720))))
    }

    @Test
    fun nullForWrongSizes() {
        val y = frame(720, 720).px
        fun none(width: Int, height: Int, stride: Int, buffer: ByteArray = y) =
            assertNull("$width x $height, stride $stride, ${buffer.size} bytes", reader.read(buffer, width, height, stride))
        none(0, 720, 720)
        none(720, 0, 720)
        none(-720, 720, 720)
        none(720, -720, 720)
        none(720, 720, 0)
        none(720, 720, -720)
        none(720, 720, 719) // the stride is smaller than the width
        none(720, 721, 720) // one row more than the buffer holds
        none(721, 720, 721)
        none(720, 720, 720, ByteArray(0))
        none(1, 1, 1)
        none(Int.MAX_VALUE, Int.MAX_VALUE, Int.MAX_VALUE)
        none(720, Int.MAX_VALUE, Int.MAX_VALUE)
        none(2, 3, Int.MAX_VALUE) // (height - 1) * stride overflows an Int
    }

    @Test
    fun oneReaderServesManyFramesAndLeavesThemAlone() {
        val first = frame(1280, 720)
        val before = first.px.copyOf()
        assertEquals(text, read(first))
        assertArrayEquals(before, first.px)
        assertNull(read(Gray(1280, 720, ByteArray(1280 * 720))))
        assertEquals(text, read(frame(640, 480)))
        assertNull(read(noise(640, 480)))
        assertEquals(text, read(first))
    }

    @Test
    fun theTextIsAPixe11Code() {
        val (secret, name) = PairingProof.parseQr(read(frame(1280, 720))!!)!!
        assertEquals("0123456789abcdeffedcba9876543210", secret.joinToString("") { "%02x".format(it) })
        assertEquals("TEST-PC", name)
    }

    @Test
    fun theLargestFrameIsQuick() {
        // With a code, and with none: then both binarizers run.
        for ((name, image) in listOf("code" to frame(1920, 1080), "noise" to noise(1920, 1080))) {
            read(image) // warm up
            val start = System.nanoTime()
            val found = read(image)
            val ms = (System.nanoTime() - start) / 1e6
            println("1920x1080 $name: $ms ms")
            if (name == "code") assertNotNull(found)
            assertTrue("$name took $ms ms", ms < 500)
        }
    }
}
