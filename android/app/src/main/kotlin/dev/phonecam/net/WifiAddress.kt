package dev.phonecam.net

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.Handler
import android.os.Looper
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketException

/** First non-loopback IPv4 address as a dotted string, or null. */
fun firstIpv4(addrs: List<InetAddress>): String? =
    addrs.firstOrNull { it is Inet4Address && !it.isLoopbackAddress && !it.isAnyLocalAddress }?.hostAddress

/**
 * Tracks the Wi-Fi IPv4 address via a ConnectivityManager network callback. [onChange] runs on a
 * ConnectivityManager binder thread with the new address (null when Wi-Fi is gone).
 */
class WifiAddressWatcher(ctx: Context, private val onChange: (String?) -> Unit) {
    private val cm = ctx.getSystemService(ConnectivityManager::class.java)
    private val addrs = HashMap<Network, String>()   // guarded by this
    @Volatile var address: String? = null
        private set

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) {
            val ip = firstIpv4(lp.linkAddresses.map { it.address })
            update { if (ip != null) addrs[network] = ip else addrs.remove(network) }
        }

        override fun onLost(network: Network) {
            update { addrs.remove(network) }
        }
    }

    private fun update(change: () -> Unit) {
        val ip = synchronized(this) { change(); addrs.values.firstOrNull() }
        if (ip != address) {
            address = ip
            onChange(ip)
        }
    }

    fun start() {
        val req = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build()
        cm.registerNetworkCallback(req, callback)
    }

    fun stop() {
        try { cm.unregisterNetworkCallback(callback) } catch (_: IllegalArgumentException) {}
    }
}

private val TETHER_INTERFACE = Regex("(rndis|usb|ncm)\\d+")

/** The phone's IPv4 on its USB tethering interface, from (interface name, addresses) pairs, or null. */
fun tetherIpv4(interfaces: List<Pair<String, List<InetAddress>>>): String? =
    interfaces.filter { TETHER_INTERFACE.matches(it.first) }.firstNotNullOfOrNull { firstIpv4(it.second) }

/**
 * Tracks the phone's address on a USB tethering cable. ConnectivityManager callbacks don't report tethered
 * interfaces, so this listens for the system's tethering broadcast and reads the interfaces. Main thread
 * only; [onChange] too.
 */
class TetherAddressWatcher(private val ctx: Context, private val onChange: () -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private var registered = false
    var address: String? = null
        private set

    private val read = Runnable {
        val ip = tetherIpv4(interfaces())
        if (ip != address) {
            address = ip
            onChange()
        }
    }

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context, intent: Intent) {
            read.run()
            main.removeCallbacks(read)
            main.postDelayed(read, SETTLE_MS)   // the address can come after the broadcast
        }
    }

    private fun interfaces(): List<Pair<String, List<InetAddress>>> = try {
        NetworkInterface.getNetworkInterfaces()?.toList().orEmpty().map { it.name to it.inetAddresses.toList() }
    } catch (_: SocketException) {
        emptyList()
    }

    fun start() {
        if (registered) return
        registered = true
        val filter = IntentFilter(ACTION_TETHER_STATE_CHANGED)
        // Exported: the sender is the network stack, which has its own uid. The broadcast is protected, so
        // other apps can't send it.
        if (Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED)
        else ctx.registerReceiver(receiver, filter)
        read.run()
    }

    fun stop() {
        if (!registered) return
        registered = false
        ctx.unregisterReceiver(receiver)
        main.removeCallbacks(read)
    }

    private companion object {
        const val ACTION_TETHER_STATE_CHANGED = "android.net.conn.TETHER_STATE_CHANGED"   // hidden in the SDK
        const val SETTLE_MS = 1000L
    }
}
