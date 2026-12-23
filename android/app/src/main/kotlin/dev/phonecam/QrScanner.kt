package dev.phonecam

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.Image
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.view.Surface
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The back camera for the QR code: a picture on [preview] ([WIDTH] x [HEIGHT]) and the newest frame to [QrReader].
 * [onText] gets each text that was read and [onFailed] a camera that does not run, both on the camera thread. The
 * caller has the camera permission, and calls [close] before anything else opens a camera.
 */
class QrScanner(
    ctx: Context, private val preview: Surface, private val onText: (String) -> Unit, private val onFailed: (String) -> Unit,
) {
    private val manager = ctx.getSystemService(CameraManager::class.java)
    private val thread = HandlerThread("phonecam-scan").apply { start() }
    private val handler = Handler(thread.looper)

    // Camera thread only.
    private var closed = false
    private var opening = false   // openCamera() has not answered yet
    private val done = CountDownLatch(1)
    private var device: CameraDevice? = null
    private var frames: ImageReader? = null
    private val reader = QrReader()
    private var pixels = ByteArray(0)

    init { handler.post { guarded(::open) } }

    /**
     * Returns when the camera is closed. No callback after that. Any thread but the camera's own. A camera that is
     * still opening is closed once it has: the thread lives until then, or it would stay open for good.
     */
    fun close() {
        handler.post {
            shut()
            endIfClosed()
        }
        done.await(3, TimeUnit.SECONDS)
    }

    private fun endIfClosed() {
        if (!closed || opening) return
        done.countDown()
        thread.quitSafely()
    }

    private fun shut() {
        closed = true
        device?.close()
        device = null
        frames?.close()
        frames = null
    }

    private fun fail(why: String) {
        if (closed) return
        shut()
        onFailed(why)   // the owner then calls close()
    }

    private fun guarded(block: () -> Unit) {
        if (closed) return
        try { block() } catch (e: Exception) { fail(e.toString()) }
    }

    @SuppressLint("MissingPermission")
    private fun open() {
        val id = manager.cameraIdList.firstOrNull {
            manager.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        } ?: return fail("no back camera")
        manager.openCamera(id, object : CameraDevice.StateCallback() {
            override fun onOpened(camera: CameraDevice) {
                opening = false
                if (closed) {
                    camera.close()
                    return endIfClosed()
                }
                device = camera
                guarded { start(camera) }
            }
            override fun onDisconnected(camera: CameraDevice) = gone(camera, "disconnected")
            override fun onError(camera: CameraDevice, error: Int) = gone(camera, "error $error")
        }, handler)
        opening = true   // after the call: it can throw, and then no callback comes
    }

    private fun gone(camera: CameraDevice, why: String) {
        val wasOpening = opening
        opening = false
        camera.close()
        if (closed) { if (wasOpening) endIfClosed() } else fail(why)
    }

    @Suppress("DEPRECATION")   // the newer call needs API 28's SessionConfiguration for nothing we use
    private fun start(camera: CameraDevice) {
        val images = ImageReader.newInstance(WIDTH, HEIGHT, ImageFormat.YUV_420_888, 2)
        frames = images
        images.setOnImageAvailableListener({ r -> guarded { r.acquireLatestImage()?.use(::read) } }, handler)
        camera.createCaptureSession(listOf(preview, images.surface), object : CameraCaptureSession.StateCallback() {
            override fun onConfigured(session: CameraCaptureSession) = guarded {
                val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                    addTarget(preview)
                    addTarget(images.surface)
                    set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE)
                }
                session.setRepeatingRequest(request.build(), null, handler)
            }
            override fun onConfigureFailed(session: CameraCaptureSession) = fail("no camera session")
        }, handler)
    }

    private fun read(image: Image) {
        val plane = image.planes[0]
        val size = plane.buffer.remaining()
        if (pixels.size != size) pixels = ByteArray(size)
        plane.buffer.get(pixels)
        val text = reader.read(pixels, image.width, image.height, plane.rowStride)
        if (text != null && !closed) onText(text)
    }

    companion object {
        const val WIDTH = 1280
        const val HEIGHT = 720
    }
}
