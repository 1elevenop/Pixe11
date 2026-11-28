package dev.phonecam.camera

import android.annotation.SuppressLint
import android.content.Context
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.util.Range
import android.view.Surface
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit

/**
 * One Camera2 device + capture session, driven by "wanted state" requests.
 *
 * Threading: every Camera2 call and callback, and all mutable state, is confined to the
 * "phonecam-camera" HandlerThread. [open] and [close] are called from other threads and block
 * (bounded) until the camera has stopped drawing into any surface that is no longer wanted — so
 * after they return the caller may release such surfaces (encoder input, destroyed preview). Opening
 * the device and configuring the new session then continue asynchronously.
 *
 * Failures of the current request (session configure failure, createCaptureSession or
 * setRepeatingRequest throwing, device error) are reported through [onFailure]; a disconnect by
 * another app is only logged.
 *
 * Repeating request: TEMPLATE_RECORD to every target, AE target fps range [fps,fps] when offered
 * (else [chooseAeRange]), also passed as session parameters so the HAL can pick a sensor mode.
 */
class CameraController(
    ctx: Context,
    private val log: (String) -> Unit = {},
    /** The current session could not be set up (or the device failed). Runs on the camera thread. */
    private val onFailure: (String) -> Unit = {},
) {
    private val manager = ctx.getSystemService(CameraManager::class.java)
    private val thread = HandlerThread("phonecam-camera").apply { start() }
    private val handler = Handler(thread.looper)
    private val executor = Executor { handler.post(it) }

    private data class Wanted(val id: String, val targets: List<Surface>, val fps: Int)

    // Camera-thread confined.
    private var wanted: Wanted? = null
    private var device: CameraDevice? = null
    private var openingId: String? = null      // openCamera() issued, onOpened/onError pending
    private var sessionGen = 0                 // bumps per session request; stale callbacks ignored

    /** Characteristics of the camera last opened (null before the first [open]). */
    @Volatile var characteristics: CameraCharacteristics? = null
        private set

    /** Streams [targets] from [cameraId] at [fps]; replaces any previous targets. */
    fun open(cameraId: String, targets: List<Surface>, fps: Int) = runSync { apply(Wanted(cameraId, targets.toList(), fps)) }

    /** Closes the device. Idempotent. */
    fun close() = runSync { apply(null) }

    /** [close] and stop the camera thread. The controller is unusable afterwards. */
    fun release() {
        close()
        thread.quitSafely()
        thread.join(1000)
    }

    private fun runSync(block: () -> Unit) {
        if (Looper.myLooper() == thread.looper) return block()
        val done = CountDownLatch(1)
        val posted = handler.post {
            try { block() } catch (e: Exception) { log("camera: $e") } finally { done.countDown() }
        }
        if (posted && !done.await(3, TimeUnit.SECONDS)) log("camera thread busy; continuing")
    }

    private fun apply(w: Wanted?) {
        wanted = w
        sessionGen++
        val dev = device
        if (dev != null && (w == null || dev.id != w.id)) closeDevice()   // synchronous teardown
        if (w == null) return
        val open = device
        when {
            open != null -> createSession(open, w)   // replaces (and unconfigures) the old session
            openingId == null -> openDevice(w.id)
            // else: onOpened picks up the latest wanted state
        }
    }

    private fun closeDevice() {
        val dev = device ?: return
        device = null
        try { dev.close() } catch (e: Exception) { log("camera close: $e") }
        log("camera ${dev.id} closed")
    }

    @SuppressLint("MissingPermission")   // the service only runs once CAMERA is granted
    private fun openDevice(id: String) {
        try {
            val ch = manager.getCameraCharacteristics(id)
            characteristics = ch
            log("opening camera $id (sensor orientation ${ch.get(CameraCharacteristics.SENSOR_ORIENTATION)})")
            openingId = id
            manager.openCamera(id, deviceCallback, handler)
        } catch (e: Exception) {
            openingId = null
            log("openCamera($id) failed: $e")
        }
    }

    private val deviceCallback = object : CameraDevice.StateCallback() {
        override fun onOpened(dev: CameraDevice) {
            openingId = null
            val w = wanted
            if (w == null || w.id != dev.id) {
                dev.close()
                if (w != null) openDevice(w.id)
                return
            }
            device = dev
            log("camera ${dev.id} opened")
            createSession(dev, w)
        }

        override fun onDisconnected(dev: CameraDevice) {
            log("camera ${dev.id} disconnected (taken by another app?)")
            lost(dev)
        }

        override fun onError(dev: CameraDevice, error: Int) {
            log("camera ${dev.id} error $error")
            val wasCurrent = device === dev
            lost(dev)
            if (wasCurrent) fail("camera ${dev.id} error $error")
        }
    }

    private fun fail(why: String) {
        try { onFailure(why) } catch (e: Exception) { log("camera onFailure threw: $e") }
    }

    private fun lost(dev: CameraDevice) {
        if (openingId == dev.id) openingId = null
        if (device === dev) device = null
        try { dev.close() } catch (_: Exception) {}
    }

    private fun createSession(dev: CameraDevice, w: Wanted) {
        val gen = ++sessionGen
        try {
            val request = buildRequest(dev, w)
            val outputs = w.targets.map { OutputConfiguration(it) }
            val cfg = SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outputs, executor,
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(s: CameraCaptureSession) {
                        if (gen != sessionGen || device !== dev) return   // superseded
                        try {
                            s.setRepeatingRequest(request, null, handler)
                            log("camera ${dev.id} streaming to ${w.targets.size} target(s) at ${w.fps} fps")
                        } catch (e: Exception) {
                            log("setRepeatingRequest failed: $e")
                            fail("setRepeatingRequest failed: $e")
                        }
                    }

                    override fun onConfigureFailed(s: CameraCaptureSession) {
                        log("camera session configure failed for ${w.targets.size} target(s)")
                        if (gen == sessionGen && device === dev) {
                            closeDevice()
                            fail("session configure failed (${w.targets.size} targets, ${w.fps} fps)")
                        }
                    }
                })
            cfg.sessionParameters = request
            dev.createCaptureSession(cfg)
        } catch (e: Exception) {
            // The old session may still own the old surfaces: drop the device so it lets go of them.
            log("createCaptureSession failed: $e")
            if (device === dev) closeDevice()
            fail("createCaptureSession failed: $e")
        }
    }

    private fun buildRequest(dev: CameraDevice, w: Wanted): CaptureRequest {
        val b = dev.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
        w.targets.forEach(b::addTarget)
        val ch = characteristics
        val range = ch?.let { chooseAeRange(aeRanges(it), w.fps) }
        if (range != null) b.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(range.first, range.last))
        else log("no AE fps range contains ${w.fps}")
        return b.build()
    }
}
