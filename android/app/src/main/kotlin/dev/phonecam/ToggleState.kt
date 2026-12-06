package dev.phonecam

/** A Start/Stop request the service has not yet confirmed. */
enum class Pending { None, Starting, Stopping }

/** Which look the button has; the colours live in res (bg_toggle_start cobalt, bg_toggle_stop danger red). */
enum class ToggleLook { Start, Stop }

/** What the single Start/Stop button shows. */
data class ToggleUi(val label: String, val look: ToggleLook, val enabled: Boolean)

/**
 * Button look for the real service state ([running]: the service exists) plus an in-flight request.
 * While a request is pending the button keeps the colour of the state it is leaving and is disabled,
 * so a double tap cannot race the service.
 */
fun toggleUi(running: Boolean, pending: Pending): ToggleUi = when (pending) {
    Pending.Starting -> ToggleUi("Starting\u2026", ToggleLook.Start, false)
    Pending.Stopping -> ToggleUi("Stopping\u2026", ToggleLook.Stop, false)
    Pending.None ->
        if (running) ToggleUi("Stop", ToggleLook.Stop, true)
        else ToggleUi("Start", ToggleLook.Start, true)
}

/** The pending request ends once the service has reached its target state. */
fun settle(pending: Pending, running: Boolean): Pending = when {
    pending == Pending.Starting && running -> Pending.None
    pending == Pending.Stopping && !running -> Pending.None
    else -> pending
}

/** The status dot beside the state line: grey stopped, amber waiting for the PC, cobalt with a PC, red on error. */
enum class StatusTone { Idle, Waiting, Live, Error }

fun statusTone(running: Boolean, pcConnected: Boolean, error: Boolean): StatusTone = when {
    !running -> StatusTone.Idle
    error -> StatusTone.Error
    pcConnected -> StatusTone.Live
    else -> StatusTone.Waiting
}
