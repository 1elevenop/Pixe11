package dev.phonecam.net

import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.provider.Settings

/** Whether to offer the USB tethering page: a PC is on the cable and tethering is not on yet. */
fun offerTethering(connected: Boolean, rndis: Boolean, ncm: Boolean): Boolean = connected && !rndis && !ncm

/**
 * Says when a PC is on the USB cable without tethering. Android turns tethering off at every unplug and lets
 * no ordinary app turn it on, so all the app can do is open the page ([openTetherSettings]).
 * Main thread only; [onChange] too.
 */
class UsbCableWatcher(private val ctx: Context, private val onChange: () -> Unit) {
    private var registered = false
    var offer = false
        private set

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context, intent: Intent) = read(intent)
    }

    private fun read(intent: Intent?) {
        fun on(key: String) = intent?.getBooleanExtra(key, false) == true
        val next = offerTethering(on("connected"), on("rndis"), on("ncm"))
        if (next != offer) {
            offer = next
            onChange()
        }
    }

    fun start() {
        if (registered) return
        registered = true
        val filter = IntentFilter(ACTION_USB_STATE)
        // Exported: the system sends it. The broadcast is protected, so other apps can't. Sticky: the return
        // value is the state now.
        read(if (Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED)
        else ctx.registerReceiver(receiver, filter))
    }

    fun stop() {
        if (!registered) return
        registered = false
        ctx.unregisterReceiver(receiver)
    }

    private companion object {
        const val ACTION_USB_STATE = "android.hardware.usb.action.USB_STATE"   // hidden in the SDK
    }
}

/** Opens the page with the USB tethering switch, or the nearest one this phone has. False when none opens. */
fun openTetherSettings(ctx: Context): Boolean {
    val pages = listOf(
        Intent("android.settings.TETHER_SETTINGS"),   // hidden in the SDK
        Intent().setClassName("com.android.settings", "com.android.settings.TetherSettings"),
        Intent().setClassName("com.android.settings", "com.android.settings.Settings\$TetherSettingsActivity"),
        Intent(Settings.ACTION_WIRELESS_SETTINGS),
    )
    return pages.any {
        try {
            ctx.startActivity(it)
            true
        } catch (_: ActivityNotFoundException) {
            false
        } catch (_: SecurityException) {   // there, but not open to other apps
            false
        }
    }
}
