package dev.phonecam

import android.content.Context
import java.security.SecureRandom
import java.util.Locale
import java.util.Random

/** A random 4-digit pairing code, leading zeros kept, always ASCII digits. */
fun generatePairingCode(rnd: Random): String = String.format(Locale.ROOT, "%04d", rnd.nextInt(10_000))

/** The pairing code, generated once and persisted in SharedPreferences. */
fun pairingCode(ctx: Context): String {
    val prefs = ctx.getSharedPreferences("phonecam", Context.MODE_PRIVATE)
    prefs.getString(KEY_CODE, null)?.let { if (it.length == 4 && it.all(Char::isDigit)) return it }
    val code = generatePairingCode(SecureRandom())
    prefs.edit().putString(KEY_CODE, code).apply()
    return code
}

private const val KEY_CODE = "pairing_code"
