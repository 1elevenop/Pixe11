package dev.phonecam

import android.annotation.SuppressLint
import android.content.Context
import dev.phonecam.net.AuthGate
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

/**
 * Replaces the persisted pairing code with a new, different one (after too many wrong codes). The new
 * one is on the disk when this returns, so a stop of the process does not bring the old one back.
 */
@SuppressLint("ApplySharedPref")
fun rotatePairingCode(ctx: Context): String {
    val code = generatePairingCode(SecureRandom(), avoid = pairingCode(ctx))
    prefs(ctx).edit().putString(KEY_CODE, code).commit()
    return code
}

/** Wrong pairing codes since the last successful pairing, persisted across service restarts. */
fun pairingFailures(ctx: Context): Int = prefs(ctx).getInt(KEY_FAILURES, 0)

/** A successful pairing: the count above starts again. The used part of the shared limit stays. */
fun resetPairingFailures(ctx: Context) {
    prefs(ctx).edit().putInt(KEY_FAILURES, 0).apply()
}

/**
 * Saves the state after a wrong code, all in one step: the count above, and the used part of the shared
 * limit ([AuthGate.sharedUsed]) with its wall-clock time. Returns when it is on the disk (commit, not
 * apply), so a stop of the process cannot lose a try that was answered. False: not saved.
 */
fun saveWrongCode(ctx: Context, failures: Int, sharedUsed: Int, wallNow: Long): Boolean =
    prefs(ctx).edit()
        .putInt(KEY_FAILURES, failures)
        .putInt(KEY_SHARED_USED, sharedUsed)
        .putLong(KEY_SHARED_USED_AT, wallNow)
        .commit()

/**
 * The used part of the shared limit for a run that starts at [wallNow]. Nothing saved: 0. When the
 * saved time is later than [wallNow], the same used part is saved again with [wallNow].
 */
fun sharedTriesUsed(ctx: Context, wallNow: Long): Int {
    val prefs = prefs(ctx)
    val used = prefs.getInt(KEY_SHARED_USED, 0)
    val savedAt = prefs.getLong(KEY_SHARED_USED_AT, 0)
    val from = AuthGate.creditFrom(savedAt, wallNow)
    if (from != savedAt) prefs.edit().putInt(KEY_SHARED_USED, used).putLong(KEY_SHARED_USED_AT, from).apply()
    return AuthGate.usedAtStart(used, savedAt, wallNow)
}

/** "Allow old versions": PC apps before 0.6 may connect with the code, unencrypted. Off until the user turns it on. */
fun loadAllowOld(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_ALLOW_OLD, false)

fun saveAllowOld(ctx: Context, on: Boolean) {
    prefs(ctx).edit().putBoolean(KEY_ALLOW_OLD, on).apply()
}

internal fun prefs(ctx: Context) = ctx.getSharedPreferences("phonecam", Context.MODE_PRIVATE)

private const val KEY_CODE = "pairing_code"
private const val KEY_ALLOW_OLD = "allow_old"
private const val KEY_FAILURES = "pairing_failures"
private const val KEY_SHARED_USED = "pairing_shared_used"
private const val KEY_SHARED_USED_AT = "pairing_shared_used_at"
