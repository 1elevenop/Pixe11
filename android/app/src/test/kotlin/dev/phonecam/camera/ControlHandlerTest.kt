package dev.phonecam.camera

import dev.phonecam.media.StreamConfig
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlHandlerTest {
    private val back = CameraCaps(
        id = "0", facing = "back", zoomMin = 1.0, zoomMax = 8.0, torch = true, ois = false, eis = true,
        evMin = -12, evMax = 12, evStep = 1.0 / 6, manualWb = true, awbModes = WB_PRESETS,
        isoRange = 100..3200, shutterNs = 100_000L..33_333_333L, focusMinDiopters = 10.0,
        afAuto = true, afContinuousVideo = true, maxAfRegions = 1, maxAeRegions = 1,
    )
    private val front = CameraCaps(id = "1", facing = "front", zoomMin = 1.0, zoomMax = 4.0)

    private val settings = mutableListOf<CameraSettings>()
    private val restarts = mutableListOf<Pair<StreamConfig, String>>()
    private var config = StreamConfig()
    private var accept = true

    private fun handler(caps: CameraCaps = back) = ControlHandler(
        caps,
        onSettings = { settings += it },
        restart = { c, id -> restarts += c to id; accept },
        config = { config },
        lookup = { id -> listOf(back, front).firstOrNull { it.id == id } },
    )

    private fun cmd(json: String) = JSONObject(json)

    @Test
    fun zoomClampedToRange() {
        val h = handler()
        h.handle(cmd("""{"cmd":"zoom","ratio":20}"""))
        assertEquals(8f, h.settings.zoomRatio)
        h.handle(cmd("""{"cmd":"zoom","ratio":0.1}"""))
        assertEquals(1f, h.settings.zoomRatio)
        h.handle(cmd("""{"cmd":"zoom","ratio":2.5}"""))
        assertEquals(2.5f, settings.last().zoomRatio)
        h.handle(cmd("""{"cmd":"zoom","ratio":"wide"}"""))   // not a number: ignored
        assertEquals(2.5f, h.settings.zoomRatio)
    }

    @Test
    fun isoNullRestoresAutoExposure() {
        val h = handler()
        h.handle(cmd("""{"cmd":"iso","value":99999}"""))
        assertEquals(3200, h.settings.iso)
        assertTrue(manualExposureFor(h.settings) != null)
        h.handle(cmd("""{"cmd":"iso","value":null}"""))
        assertNull(h.settings.iso)
        assertNull(settings.last().iso)
        assertNull(manualExposureFor(h.settings))   // both null: AE back on
    }

    @Test
    fun shutterAndIsoBothRequiredForManualExposure() {
        // Either one alone switches AE off; the other is filled from the last auto value (or mid-range).
        val shutterOnly = resolveManualExposure(null, 10_000_000L, 100..3200, 100_000L..33_333_333L, 30, autoIso = 400, autoExposureNs = null)
        assertEquals(ManualExposure(400, 10_000_000L, 33_333_333L), shutterOnly)
        val isoOnly = resolveManualExposure(800, null, 100..3200, 100_000L..33_333_333L, 30, autoIso = null, autoExposureNs = 5_000_000L)
        assertEquals(ManualExposure(800, 5_000_000L, 33_333_333L), isoOnly)
        // No auto values seen yet: geometric mid ISO, half a frame of exposure.
        val noAuto = resolveManualExposure(null, 2_000_000L, 100..1600, 100_000L..33_333_333L, 30, null, null)!!
        assertEquals(400, noAuto.iso)
        val noAutoShutter = resolveManualExposure(100, null, 100..1600, 100_000L..1_000_000_000L, 30, null, null)!!
        assertEquals(16_666_666L, noAutoShutter.exposureNs)
        // Exposure never exceeds one frame at the stream fps.
        val capped = resolveManualExposure(100, 30_000_000L, 100..1600, 100_000L..1_000_000_000L, 60, null, null)!!
        assertEquals(16_666_666L, capped.exposureNs)
        assertEquals(16_666_666L, capped.frameDurationNs)
        assertNull(resolveManualExposure(null, null, 100..1600, 100_000L..33_333_333L, 30, 400, 1_000_000L))
    }

    @Test
    fun focusNullRestoresContinuousAf() {
        val h = handler()
        h.handle(cmd("""{"cmd":"focus_distance","diopters":50}"""))
        assertEquals(10f, h.settings.focusDiopters)
        assertEquals(AfMode.OFF, afModeFor(h.settings, back))
        h.handle(cmd("""{"cmd":"focus_point","x":0.5,"y":0.5}"""))
        h.handle(cmd("""{"cmd":"focus_distance","diopters":null}"""))
        assertNull(h.settings.focusDiopters)
        assertNull(h.settings.focusPoint)
        assertEquals(AfMode.CONTINUOUS_VIDEO, afModeFor(h.settings, back))
    }

    @Test
    fun focusPointClampedToUnitSquare() {
        val h = handler()
        h.handle(cmd("""{"cmd":"focus_point","x":1.7,"y":-0.2}"""))
        assertEquals(1f to 0f, h.settings.focusPoint)
        assertEquals(1, h.settings.focusTriggerId)
        assertEquals(AfMode.AUTO, afModeFor(h.settings, back))
        assertEquals(AfTrigger.START, afTriggerFor(CameraSettings(), h.settings))
        h.handle(cmd("""{"cmd":"focus_point","x":0.25,"y":0.75}"""))
        assertEquals(0.25f to 0.75f, h.settings.focusPoint)
        assertEquals(2, h.settings.focusTriggerId)
        h.handle(cmd("""{"cmd":"focus_point","x":"left"}"""))   // ignored
        assertEquals(2, h.settings.focusTriggerId)
    }

    @Test
    fun wbManualRequiresKelvinInRange() {
        val h = handler()
        h.handle(cmd("""{"cmd":"wb","mode":"manual","kelvin":500}"""))
        assertEquals("manual", h.settings.awbMode)
        assertEquals(2000, h.settings.kelvin)
        h.handle(cmd("""{"cmd":"wb","mode":"manual","kelvin":15000}"""))
        assertEquals(10000, h.settings.kelvin)
        h.handle(cmd("""{"cmd":"wb","mode":"manual"}"""))   // no kelvin: keep the last one
        assertEquals(10000, h.settings.kelvin)
        h.handle(cmd("""{"cmd":"wb","mode":"cloudy"}"""))
        assertEquals("cloudy", h.settings.awbMode)
        assertNull(h.settings.kelvin)
        h.handle(cmd("""{"cmd":"wb","mode":"purple"}"""))   // unknown mode ignored
        assertEquals("cloudy", h.settings.awbMode)

        val presetsOnly = handler(back.copy(manualWb = false))
        presetsOnly.handle(cmd("""{"cmd":"wb","mode":"manual","kelvin":4000}"""))
        assertEquals("auto", presetsOnly.settings.awbMode)
        assertNull(presetsOnly.settings.kelvin)
    }

    @Test
    fun streamCommandRestartsWithNewConfig() {
        val h = handler()
        h.handle(cmd("""{"cmd":"zoom","ratio":2}"""))
        h.handle(cmd("""{"cmd":"stream","width":1280,"height":720,"fps":60,"bitrate_kbps":8000,"codec":"hevc"}"""))
        assertEquals(listOf(StreamConfig(1280, 720, 60, 8000, "hevc") to "0"), restarts)
        assertEquals(2f, h.settings.zoomRatio)   // settings survive a stream restart
    }

    @Test
    fun switchCameraRestartsWithSameStreamConfig() {
        config = StreamConfig(1280, 720, 30, 8000, "h264")
        val h = handler()
        h.handle(cmd("""{"cmd":"torch","on":true}"""))
        h.handle(cmd("""{"cmd":"zoom","ratio":6}"""))
        settings.clear()
        h.handle(cmd("""{"cmd":"switch_camera","id":"1"}"""))
        assertEquals(listOf(config to "1"), restarts)
        assertEquals("1", h.caps.id)
        assertEquals(CameraSettings(), h.settings)          // new camera starts from defaults
        assertEquals(CameraSettings(), settings.first())    // pushed before the restart
        h.handle(cmd("""{"cmd":"zoom","ratio":6}"""))
        assertEquals(4f, h.settings.zoomRatio)               // clamped to the new camera

        restarts.clear()
        h.handle(cmd("""{"cmd":"switch_camera","id":"9"}"""))   // unknown camera
        h.handle(cmd("""{"cmd":"switch_camera","id":"1"}"""))   // already current
        assertTrue(restarts.isEmpty())
    }

    @Test
    fun rejectedSwitchKeepsCameraAndSettings() {
        val h = handler()
        h.handle(cmd("""{"cmd":"torch","on":true}"""))
        accept = false
        h.handle(cmd("""{"cmd":"switch_camera","id":"1"}"""))
        assertEquals("0", h.caps.id)
        assertTrue(h.settings.torch)
        assertTrue(settings.last().torch)   // restored on the controller too
    }

    @Test
    fun unknownCommandIgnored() {
        val h = handler()
        for (c in listOf("""{"cmd":"selfdestruct"}""", """{"nocmd":1}""", """{"cmd":"mic","on":false}""",
                         """{"cmd":"keyframe"}""", """{"cmd":"torch"}""", """{"cmd":"iso","value":"high"}""")) {
            h.handle(cmd(c))
        }
        assertTrue(settings.isEmpty())
        assertTrue(restarts.isEmpty())
        assertEquals(CameraSettings(), h.settings)
    }

    @Test
    fun capabilityGatedCommandsIgnoredWithoutCapability() {
        val h = handler(front)
        for (c in listOf("""{"cmd":"torch","on":true}""", """{"cmd":"iso","value":400}""",
                         """{"cmd":"shutter","ns":1000000}""", """{"cmd":"focus_distance","diopters":2}""")) {
            h.handle(cmd(c))
        }
        assertEquals(CameraSettings(), h.settings)
        assertTrue(settings.isEmpty())
    }

    @Test
    fun locksEvAndStabilization() {
        val h = handler()
        h.handle(cmd("""{"cmd":"ae_lock","on":true}"""))
        h.handle(cmd("""{"cmd":"exposure_comp","index":-40}"""))
        h.handle(cmd("""{"cmd":"stabilization","on":true}"""))
        h.handle(cmd("""{"cmd":"shutter","ns":1}"""))
        assertTrue(h.settings.aeLock)
        assertEquals(-12, h.settings.evIndex)
        assertTrue(h.settings.stabilization)
        assertEquals(100_000L, h.settings.shutterNs)
        h.handle(cmd("""{"cmd":"af_lock","on":true}"""))
        assertTrue(h.settings.afLock)
        assertEquals(AfTrigger.START, afTriggerFor(CameraSettings(), h.settings))   // lock where it is
        val locked = h.settings
        h.handle(cmd("""{"cmd":"af_lock","on":false}"""))
        assertEquals(AfTrigger.CANCEL, afTriggerFor(locked, h.settings))
        assertNull(afTriggerFor(h.settings, h.settings))
    }

    private fun manualExposureFor(s: CameraSettings) =
        resolveManualExposure(s.iso, s.shutterNs, back.isoRange!!, back.shutterNs!!, 30, null, null)

    @Test
    fun stabilizationDefaultsOffLikeThePcCheckbox() {
        assertFalse(CameraSettings().stabilization)
        assertFalse(CameraSettings.defaultsFor(back).stabilization)
    }

    @Test
    fun sessionResetGoesBackToDefaultCameraAndDefaults() {
        val h = handler(front)
        h.handle(cmd("""{"cmd":"zoom","ratio":3}"""))
        settings.clear()
        h.reset(back)
        assertEquals("0", h.caps.id)
        assertEquals(CameraSettings.defaultsFor(back), h.settings)
        assertEquals(listOf(CameraSettings.defaultsFor(back)), settings)   // pushed to the camera
        assertTrue(restarts.isEmpty())   // the service moves the stream itself
        h.reset(back)                    // pushed again even when unchanged (controller may differ)
        assertEquals(2, settings.size)
        h.handle(cmd("""{"cmd":"torch","on":true}"""))
        assertTrue(h.settings.torch)     // the reset camera's capabilities apply
    }
}
