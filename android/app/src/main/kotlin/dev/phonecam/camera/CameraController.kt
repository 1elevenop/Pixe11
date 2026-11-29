package dev.phonecam.camera

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Rect
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.hardware.camera2.params.ColorSpaceTransform
import android.hardware.camera2.params.MeteringRectangle
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.RggbChannelVector
import android.hardware.camera2.params.SessionConfiguration
import android.os.Build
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
 * (else [chooseAeRange]), also passed as session parameters so the HAL can pick a sensor mode, plus
 * the current [CameraSettings] (see [applySettings]). Settings survive new sessions on the same
 * camera; the service resets them when it switches camera.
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

    private data class Wanted(val id: String, val targets: List<Surface>, val fps: Int, val frame: Size2)

    // Camera-thread confined.
    private var wanted: Wanted? = null
    private var device: CameraDevice? = null
    private var openingId: String? = null      // openCamera() issued, onOpened/onError pending (full lens id)
    private var deviceLens: String? = null     // the lens id ([LensId]) the open device streams
    private var sessionGen = 0                 // bumps per session request; stale callbacks ignored
    private var settings = CameraSettings()    // latest wanted settings
    private var session: CameraCaptureSession? = null   // configured and streaming `sessionWanted`
    private var sessionWanted: Wanted? = null
    private var applied = CameraSettings()     // what the repeating request of `session` carries
    private var caps: CameraCaps? = null       // of the device being opened / open
    private val capsCache = HashMap<String, CameraCaps>()
    // Last values seen while AE / AWB ran automatically (seed manual exposure and manual WB).
    private var autoIso: Int? = null
    private var autoExposureNs: Long? = null
    private var autoGains: FloatArray? = null
    private var autoTransform: ColorSpaceTransform? = null

    /** Characteristics of the camera last opened (null before the first [open]). */
    @Volatile var characteristics: CameraCharacteristics? = null
        private set

    /**
     * Streams [targets] from [cameraId] at [fps]; replaces any previous targets. [frame] is the
     * stream size (its aspect ratio maps tap points to sensor regions).
     */
    fun open(cameraId: String, targets: List<Surface>, fps: Int, frame: Size2) =
        runSync { apply(Wanted(cameraId, targets.toList(), fps, frame)) }

    /**
     * Applies [s] to the running session (re-issues the repeating request, plus a one-shot AF
     * trigger when [afTriggerFor] asks for one) and to every later session. Async; never throws.
     */
    fun applySettings(s: CameraSettings) {
        handler.post {
            try {
                if (s != settings) {
                    settings = s
                    reissue()
                }
            } catch (e: Exception) {
                log("applySettings failed: $e")
            }
        }
    }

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
        session = null   // superseded: no more settings re-issues into it
        val dev = device
        if (dev != null && (w == null || deviceLens != w.id)) closeDevice()   // synchronous teardown (also on a lens change)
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
        deviceLens = null
        session = null
        try { dev.close() } catch (e: Exception) { log("camera close: $e") }
        log("camera ${dev.id} closed")
    }

    @SuppressLint("MissingPermission")   // the service only runs once CAMERA is granted
    private fun openDevice(id: String) {
        try {
            val ch = lensCharacteristics(manager, id)
            characteristics = ch
            caps = capsCache.getOrPut(id) { capsFor(id, ch) }
            autoIso = null
            autoExposureNs = null
            autoGains = null
            autoTransform = null
            log("opening camera $id (sensor orientation ${ch.get(CameraCharacteristics.SENSOR_ORIENTATION)})")
            openingId = id
            manager.openCamera(LensId.parse(id).logical, deviceCallback, handler)
        } catch (e: Exception) {
            openingId = null
            log("openCamera($id) failed: $e")
        }
    }

    private val deviceCallback = object : CameraDevice.StateCallback() {
        override fun onOpened(dev: CameraDevice) {
            val opened = openingId
            openingId = null
            val w = wanted
            if (w == null || w.id != opened) {
                dev.close()
                if (w != null) openDevice(w.id)
                return
            }
            device = dev
            deviceLens = opened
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
        if (openingId?.let { LensId.parse(it).logical } == dev.id) openingId = null
        if (device === dev) {
            device = null
            session = null
        }
        try { dev.close() } catch (_: Exception) {}
    }

    private fun createSession(dev: CameraDevice, w: Wanted) {
        val gen = ++sessionGen
        try {
            val request = requestBuilder(dev, w).build()
            val physical = LensId.parse(w.id).physical
            val outputs = w.targets.map { s ->
                OutputConfiguration(s).also { if (physical != null) it.setPhysicalCameraId(physical) }
            }
            val cfg = SessionConfiguration(SessionConfiguration.SESSION_REGULAR, outputs, executor,
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(s: CameraCaptureSession) {
                        if (gen != sessionGen || device !== dev) return   // superseded
                        try {
                            session = s
                            sessionWanted = w
                            issue(s, dev, w, CameraSettings())   // fresh AF state: re-lock / re-tap if needed
                            log("camera ${dev.id} streaming to ${w.targets.size} target(s) at ${w.fps} fps")
                        } catch (e: Exception) {
                            session = null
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
            if (physical != null && Build.VERSION.SDK_INT >= 29) {
                val ok = try { dev.isSessionConfigurationSupported(cfg) } catch (e: Exception) { log("lens check: $e"); null }
                log("camera ${dev.id} lens $physical: session supported = $ok")
            }
            dev.createCaptureSession(cfg)
        } catch (e: Exception) {
            // The old session may still own the old surfaces: drop the device so it lets go of them.
            log("createCaptureSession failed: $e")
            if (device === dev) closeDevice()
            fail("createCaptureSession failed: $e")
        }
    }

    /** Re-issues the running session's request with the current settings. */
    private fun reissue() {
        val s = session ?: return
        val dev = device ?: return
        val w = sessionWanted ?: return
        try {
            issue(s, dev, w, applied)
        } catch (e: Exception) {
            log("re-issuing request with $settings failed: $e")   // the previous request keeps running
        }
    }

    /** Sets the repeating request for [settings]; then a one-shot AF trigger if going from [prev] needs one. */
    private fun issue(s: CameraCaptureSession, dev: CameraDevice, w: Wanted, prev: CameraSettings) {
        val now = settings
        val b = requestBuilder(dev, w)
        s.setRepeatingRequest(b.build(), results, handler)
        applied = now
        val c = caps
        val trigger = if (c != null && afModeFor(now, c) != null) afTriggerFor(prev, now) else null
        if (trigger != null) {
            b.set(CaptureRequest.CONTROL_AF_TRIGGER,
                if (trigger == AfTrigger.START) CameraMetadata.CONTROL_AF_TRIGGER_START else CameraMetadata.CONTROL_AF_TRIGGER_CANCEL)
            s.capture(b.build(), null, handler)
        }
        if (now != prev) log("camera ${dev.id} settings $now${trigger?.let { " (AF trigger $it)" } ?: ""}")
    }

    private fun requestBuilder(dev: CameraDevice, w: Wanted): CaptureRequest.Builder {
        val b = dev.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
        w.targets.forEach(b::addTarget)
        val ch = characteristics
        val range = ch?.let { chooseAeRange(aeRanges(it), w.fps) }
        if (range != null) b.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(range.first, range.last))
        else log("no AE fps range contains ${w.fps}")
        caps?.let { applyTo(b, settings, it, w) }
        return b
    }

    /** CameraSettings -> CaptureRequest keys (the mapping table is in the Task 12 report). */
    private fun applyTo(b: CaptureRequest.Builder, s: CameraSettings, c: CameraCaps, w: Wanted) {
        val zoom = s.zoomRatio.toDouble().coerceIn(c.zoomRange).toFloat()
        var fov = IntRect(0, 0, c.activeWidth, c.activeHeight)   // region coordinates the stream sees
        if (c.zoomRatioControl && Build.VERSION.SDK_INT >= 30) {
            b.set(CaptureRequest.CONTROL_ZOOM_RATIO, zoom)   // regions stay in post-zoom (full array) coordinates
        } else if (c.activeWidth > 0 && c.activeHeight > 0) {
            fov = centredCrop(c.activeWidth, c.activeHeight, zoom)
            b.set(CaptureRequest.SCALER_CROP_REGION, fov.toRect())
        }

        if (c.torch) {
            b.set(CaptureRequest.FLASH_MODE, if (s.torch) CameraMetadata.FLASH_MODE_TORCH else CameraMetadata.FLASH_MODE_OFF)
        }

        val manual = if (c.isoRange != null && c.shutterNs != null) {
            resolveManualExposure(s.iso, s.shutterNs, c.isoRange, c.shutterNs, w.fps, autoIso, autoExposureNs)
        } else null
        if (manual != null) {
            b.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_OFF)
            b.set(CaptureRequest.SENSOR_SENSITIVITY, manual.iso)
            b.set(CaptureRequest.SENSOR_EXPOSURE_TIME, manual.exposureNs)
            b.set(CaptureRequest.SENSOR_FRAME_DURATION, manual.frameDurationNs)
        } else {
            b.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_ON)
            b.set(CaptureRequest.CONTROL_AE_LOCK, s.aeLock)
            b.set(CaptureRequest.CONTROL_AE_EXPOSURE_COMPENSATION, s.evIndex.coerceIn(c.evRange))
        }

        val af = afModeFor(s, c)
        val point = s.focusPoint
        if (point != null && c.activeWidth > 0 && c.activeHeight > 0) {
            val r = meteringRect(point.first, point.second, fov, w.frame.width, w.frame.height)
            val regions = arrayOf(MeteringRectangle(r.left, r.top, r.width, r.height, MeteringRectangle.METERING_WEIGHT_MAX))
            if (c.maxAeRegions > 0) b.set(CaptureRequest.CONTROL_AE_REGIONS, regions)
            if (c.maxAfRegions > 0 && af != null && af != AfMode.OFF) b.set(CaptureRequest.CONTROL_AF_REGIONS, regions)
        }
        when (af) {
            AfMode.OFF -> {
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_OFF)
                b.set(CaptureRequest.LENS_FOCUS_DISTANCE,
                    (s.focusDiopters ?: 0f).coerceIn(0f, (c.focusMinDiopters ?: 0.0).toFloat()))
            }
            AfMode.AUTO -> b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_AUTO)
            AfMode.CONTINUOUS_VIDEO -> b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
            null -> {}   // fixed focus / no usable AF mode: template default
        }

        if (s.awbMode == "manual" && c.manualWb) {
            val g = kelvinToGains(s.kelvin ?: KELVIN_REFERENCE, autoGains)
            b.set(CaptureRequest.CONTROL_AWB_MODE, CameraMetadata.CONTROL_AWB_MODE_OFF)
            b.set(CaptureRequest.COLOR_CORRECTION_MODE, CameraMetadata.COLOR_CORRECTION_MODE_TRANSFORM_MATRIX)
            b.set(CaptureRequest.COLOR_CORRECTION_GAINS, RggbChannelVector(g[0], g[1], g[2], g[3]))
            autoTransform?.let { b.set(CaptureRequest.COLOR_CORRECTION_TRANSFORM, it) }
        } else {
            val mode = AWB_MODES[s.awbMode]?.takeIf { s.awbMode in c.awbModes } ?: CameraMetadata.CONTROL_AWB_MODE_AUTO
            b.set(CaptureRequest.CONTROL_AWB_MODE, mode)
        }

        val stab = stabilizationFor(s.stabilization, c)
        stab.ois?.let {
            b.set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE,
                if (it) CameraMetadata.LENS_OPTICAL_STABILIZATION_MODE_ON else CameraMetadata.LENS_OPTICAL_STABILIZATION_MODE_OFF)
        }
        stab.eis?.let {
            b.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE,
                if (it) CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_ON else CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
        }
    }

    /** Remembers the auto exposure / white balance of the latest frames (camera thread). */
    private val results = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(s: CameraCaptureSession, request: CaptureRequest, result: TotalCaptureResult) {
            if (result.get(CaptureResult.CONTROL_AE_MODE) == CameraMetadata.CONTROL_AE_MODE_ON) {
                result.get(CaptureResult.SENSOR_SENSITIVITY)?.let { autoIso = it }
                result.get(CaptureResult.SENSOR_EXPOSURE_TIME)?.let { autoExposureNs = it }
            }
            if (result.get(CaptureResult.CONTROL_AWB_MODE) == CameraMetadata.CONTROL_AWB_MODE_AUTO) {
                result.get(CaptureResult.COLOR_CORRECTION_GAINS)?.let {
                    autoGains = floatArrayOf(it.red, it.greenEven, it.greenOdd, it.blue)
                }
                result.get(CaptureResult.COLOR_CORRECTION_TRANSFORM)?.let { autoTransform = it }
            }
        }
    }
}

private fun IntRect.toRect() = Rect(left, top, left + width, top + height)
