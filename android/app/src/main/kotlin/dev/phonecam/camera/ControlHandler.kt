package dev.phonecam.camera

import dev.phonecam.media.StreamConfig
import org.json.JSONObject

/**
 * Turns CONTROL commands into [CameraSettings] (clamped to the current camera's [caps]) and stream
 * restarts. Pure: no android types, so it is JVM-tested; the service runs it on its control thread.
 *
 * - Camera settings commands produce a new settings value, pushed through [onSettings] only when it
 *   actually changed. Commands for a capability the camera lacks, unknown commands, and values of
 *   the wrong type are ignored (logged), never thrown.
 * - `stream` calls [restart] with [config] merged with the command, on the current camera; settings
 *   are kept (the camera re-applies them to the new session).
 * - `switch_camera` resets settings to the new camera's defaults (pushed first, so the new session
 *   starts from them) and calls [restart] with the unchanged stream config. If [restart] rejects it
 *   (returns false) the old camera and settings are restored.
 * - `keyframe` and `mic` are not camera controls; the service handles them.
 * - [reset] starts a new client session: the given (default) camera with its default settings.
 */
class ControlHandler(
    caps: CameraCaps,
    private val onSettings: (CameraSettings) -> Unit,
    /** Restart streaming with this config on this camera; false = rejected, nothing changed. */
    private val restart: (StreamConfig, cameraId: String) -> Boolean,
    private val config: () -> StreamConfig = { StreamConfig() },
    private val lookup: (String) -> CameraCaps? = { null },
    private val log: (String) -> Unit = {},
    /** A camera's settings when it is opened, reset or switched to (the service restores its focus). */
    private val defaults: (CameraCaps) -> CameraSettings = { CameraSettings.defaultsFor(it) },
) {
    var caps: CameraCaps = caps
        private set
    var settings: CameraSettings = defaults(caps)
        private set

    /**
     * New client session: [to] (the default camera) with [CameraSettings.defaultsFor] settings, always
     * pushed through [onSettings] (the PC shows defaults after every HELLO). Moving the stream to
     * that camera is the caller's job.
     */
    fun reset(to: CameraCaps) {
        caps = to
        settings = defaults(to)
        onSettings(settings)
    }

    fun handle(cmd: JSONObject) {
        val name = cmd.optString("cmd")
        val s = settings
        val next: CameraSettings? = when (name) {
            "zoom" -> cmd.number("ratio")?.let { s.copy(zoomRatio = it.coerceIn(caps.zoomRange).toFloat()) }
            "torch" -> cmd.bool("on")?.takeIf { caps.torch }?.let { s.copy(torch = it) }
            "focus_point" -> {
                val x = cmd.number("x")
                val y = cmd.number("y")
                if (x == null || y == null) null
                else s.copy(focusPoint = x.coerceIn(0.0, 1.0).toFloat() to y.coerceIn(0.0, 1.0).toFloat(),
                            focusTriggerId = s.focusTriggerId + 1)
            }
            // Unlocking also drops a tap-to-focus point: AF returns to continuous scanning.
            "af_lock" -> cmd.bool("on")?.let { on -> if (on) s.copy(afLock = true) else s.copy(afLock = false, focusPoint = null) }
            "ae_lock" -> cmd.bool("on")?.let { s.copy(aeLock = it) }
            "exposure_comp" -> cmd.number("index")?.let { s.copy(evIndex = it.toInt().coerceIn(caps.evRange)) }
            "wb" -> wb(cmd, s)
            "iso" -> caps.isoRange?.let { range ->
                if (cmd.isNullValue("value")) s.copy(iso = null)
                else cmd.number("value")?.let { s.copy(iso = it.toInt().coerceIn(range)) }
            }
            "shutter" -> caps.shutterNs?.let { range ->
                if (cmd.isNullValue("ns")) s.copy(shutterNs = null)
                else cmd.number("ns")?.let { s.copy(shutterNs = it.toLong().coerceIn(range)) }
            }
            "focus_distance" -> caps.focusMinDiopters?.let { max ->
                // null = autofocus: also forget any tap point, so AF is plain continuous again.
                if (cmd.isNullValue("diopters")) s.copy(focusDiopters = null, focusPoint = null)
                else cmd.number("diopters")?.let { s.copy(focusDiopters = it.coerceIn(0.0, max).toFloat()) }
            }
            "stabilization" -> cmd.bool("on")?.takeIf { caps.ois || caps.eis }?.let { s.copy(stabilization = it) }
            "stream" -> { restart(config().merge(cmd), caps.id); return }
            "switch_camera" -> { switchCamera(cmd.optString("id")); return }
            else -> { log("CONTROL $name ignored (not a camera command)"); return }
        }
        if (next == null) {
            log("CONTROL $name ignored: unsupported here or bad value in $cmd")
            return
        }
        if (next != s) {
            settings = next
            onSettings(next)
        }
    }

    private fun wb(cmd: JSONObject, s: CameraSettings): CameraSettings? {
        val mode = cmd.optString("mode")
        return when {
            mode == "manual" && caps.manualWb -> {
                val k = cmd.number("kelvin")?.toInt() ?: s.kelvin ?: KELVIN_REFERENCE
                s.copy(awbMode = mode, kelvin = k.coerceIn(KELVIN_RANGE))
            }
            mode != "manual" && mode in caps.awbModes -> s.copy(awbMode = mode, kelvin = null)
            else -> null
        }
    }

    private fun switchCamera(id: String) {
        if (id == caps.id) return
        val target = lookup(id) ?: return log("switch_camera: unknown camera '$id'")
        val oldCaps = caps
        val oldSettings = settings
        caps = target
        settings = defaults(target)
        onSettings(settings)
        val ok = try {
            restart(config(), id)
        } catch (e: Exception) {
            log("switch_camera $id failed: $e")
            false
        }
        if (!ok) {
            log("switch_camera $id rejected; staying on ${oldCaps.id}")
            caps = oldCaps
            settings = oldSettings
            onSettings(oldSettings)
        }
    }
}

/** A finite number at [key], or null (missing, null, or not a number). */
private fun JSONObject.number(key: String): Double? =
    (opt(key) as? Number)?.toDouble()?.takeIf { it.isFinite() }

private fun JSONObject.bool(key: String): Boolean? = opt(key) as? Boolean

/** [key] is JSON null or absent: "back to auto". */
private fun JSONObject.isNullValue(key: String): Boolean = isNull(key)
