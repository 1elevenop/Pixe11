package dev.phonecam

const val TOGGLE_GREEN = 0xFF2E9E5B.toInt()
const val TOGGLE_RED = 0xFFF5332C.toInt()
const val TOGGLE_ON_COLOR = 0xFF000000.toInt()

/** A Start/Stop request the service has not yet confirmed. */
enum class Pending { None, Starting, Stopping }

/** What the single Start/Stop button shows. */
data class ToggleUi(val label: String, val color: Int, val textColor: Int, val enabled: Boolean)

/**
 * Button look for the real service state ([running]: the service exists) plus an in-flight request.
 * While a request is pending the button keeps the colour of the state it is leaving and is disabled,
 * so a double tap cannot race the service.
 */
fun toggleUi(running: Boolean, pending: Pending): ToggleUi = when (pending) {
    Pending.Starting -> ToggleUi("Starting\u2026", TOGGLE_GREEN, TOGGLE_ON_COLOR, false)
    Pending.Stopping -> ToggleUi("Stopping\u2026", TOGGLE_RED, TOGGLE_ON_COLOR, false)
    Pending.None ->
        if (running) ToggleUi("Stop", TOGGLE_RED, TOGGLE_ON_COLOR, true)
        else ToggleUi("Start", TOGGLE_GREEN, TOGGLE_ON_COLOR, true)
}

/** The pending request ends once the service has reached its target state. */
fun settle(pending: Pending, running: Boolean): Pending = when {
    pending == Pending.Starting && running -> Pending.None
    pending == Pending.Stopping && !running -> Pending.None
    else -> pending
}
