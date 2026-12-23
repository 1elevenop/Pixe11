package dev.phonecam

import com.google.zxing.BinaryBitmap
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.GlobalHistogramBinarizer
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader

private const val MAX_SIDE = 720

/** Reads the QR code in one camera frame: the Y plane only, and only its centred square. */
class QrReader {
    // For one thread only: the buffer and the decoder are reused between calls.
    private var square = ByteArray(0)
    private val decoder = QRCodeReader()

    /**
     * The text of the code, or null when there is none or the arguments do not describe a frame. Never throws.
     * The last row of [y] may end after [width] bytes.
     */
    fun read(y: ByteArray, width: Int, height: Int, stride: Int): String? {
        if (width <= 0 || height <= 0 || stride < width || y.size < (height - 1L) * stride + width) return null
        val side = minOf(width, height, MAX_SIDE)
        if (square.size != side * side) square = ByteArray(side * side)
        val start = (height - side) / 2 * stride + (width - side) / 2
        for (row in 0 until side) {
            y.copyInto(square, row * side, start + row * stride, start + row * stride + side)
        }
        val source = PlanarYUVLuminanceSource(square, side, side, 0, 0, side, side, false)
        // The second one reads some pictures that the first cannot, such as very faint ones.
        return decode(BinaryBitmap(HybridBinarizer(source))) ?: decode(BinaryBitmap(GlobalHistogramBinarizer(source)))
    }

    private fun decode(image: BinaryBitmap): String? =
        try {
            decoder.decode(image).text
        } catch (_: Exception) { // no code, a damaged one, or a picture too small for ZXing
            null
        }
}
