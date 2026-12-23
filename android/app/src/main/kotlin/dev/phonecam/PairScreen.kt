package dev.phonecam

import dev.phonecam.net.PairingSession
import dev.phonecam.net.PairingSession.State

/** Why the scanner shows no picture; null: it can run. */
enum class NoScan { Permission, Busy, Failed }

/**
 * What [PairActivity] shows. [scan]: the scanner runs. [digits]: the 6 digits exactly as the session gave them,
 * [match]: "They match" is there; [again]: "Try again".
 */
data class PairScreen(
    val title: String, val text: String, val digits: String? = null, val scan: Boolean = false,
    val match: Boolean = false, val again: Boolean = false, val allowCamera: Boolean = false, val done: Boolean = false,
)

/**
 * [scannedPc]: the name in the QR code that was read, null before that. [confirmed]: the user tapped "They match"
 * for [State.Digits.text].
 */
fun pairScreen(state: State, scannedPc: String?, confirmed: Boolean, noScan: NoScan?): PairScreen = when (state) {
    is State.Digits ->
        if (confirmed) PairScreen(state.pcName, "Now confirm on the PC too.", digits = state.text)
        else PairScreen(state.pcName, "Is this the same number on the PC?", digits = state.text, match = true)
    is State.Done -> PairScreen("Paired", "${state.pcName} can now connect without a code.", done = true)
    is State.Failed -> PairScreen("Not paired", failureText(state.reason), again = true)
    State.Closed -> PairScreen("Not paired", "Pairing is closed.", again = true)
    State.Waiting -> when {
        scannedPc != null -> PairScreen(scannedPc.ifEmpty { "PC" }, "Code read. Waiting for the PC.")
        noScan == null -> PairScreen("Scan the code", "In Pixe11 on the PC, pick this phone and Connect. Then point the camera at the code. $NUMBERS", scan = true)
        noScan == NoScan.Permission -> PairScreen("Compare numbers", "Pixe11 may not use the camera, so it cannot scan. $NUMBERS", allowCamera = true)
        noScan == NoScan.Busy -> PairScreen("Compare numbers", "The camera is sending to a PC, so it cannot scan. $NUMBERS")
        else -> PairScreen("Compare numbers", "The camera did not start, so it cannot scan. $NUMBERS")
    }
}

private const val NUMBERS = "Or choose \"Can't scan? Compare numbers\" on the PC."

private fun failureText(reason: String): String = when (reason) {
    PairingSession.TIMEOUT -> "The 2 minutes are over. Nothing was saved."
    PairingSession.WRONG -> "The check between this phone and the PC failed. Nothing was saved."
    PairingSession.CANCELLED -> "It was cancelled on the PC. Nothing was saved."
    PairingSession.LOST -> "The connection to the PC ended. Nothing was saved."
    PairingSession.FULL -> "This phone has too many paired PCs. Remove one under Paired PCs."
    PairingSession.NOT_SAVED -> "The phone could not save the pairing. Is its storage full?"
    PairingSession.NO_PC -> "No PC answered with that code. Look at the newest code on the PC, and check that both are on the same network."
    else -> "Nothing was saved."
}
