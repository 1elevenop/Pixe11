package dev.phonecam

import android.content.Context
import java.security.SecureRandom
import java.util.Locale
import java.util.Random

/** A random 4-digit pairing code, leading zeros kept, always ASCII digits; never equal to [avoid]. */
fun generatePairingCode(rnd: Random, avoid: String? = null): String {
    while (true) {
        val code = String.format(Locale.ROOT, "%04d", rnd.nextInt(10_000))
        if (code != avoid) return code
    }
}

/** The pairing code, generated once and persisted in SharedPreferences. */
fun pairingCode(ctx: Context): String {
    val prefs = prefs(ctx)
    prefs.getString(KEY_CODE, null)?.let { if (it.length == 4 && it.all(Char::isDigit)) return it }
    val code = generatePairingCode(SecureRandom())
    prefs.edit().putString(KEY_CODE, code).apply()
    return code
}

/** Replaces the persisted pairing code with a new, different one (after too many wrong codes). */
fun rotatePairingCode(ctx: Context): String {
    val code = generatePairingCode(SecureRandom(), avoid = pairingCode(ctx))
    prefs(ctx).edit().putString(KEY_CODE, code).apply()
    return code
}

/** Wrong pairing codes since the last successful pairing, persisted across service restarts. */
fun pairingFailures(ctx: Context): Int = prefs(ctx).getInt(KEY_FAILURES, 0)

fun setPairingFailures(ctx: Context, failures: Int) {
    prefs(ctx).edit().putInt(KEY_FAILURES, failures).apply()
}

internal fun prefs(ctx: Context) = ctx.getSharedPreferences("phonecam", Context.MODE_PRIVATE)

private const val KEY_CODE = "pairing_code"
private const val KEY_FAILURES = "pairing_failures"
