package dev.phonecam.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import java.net.Inet4Address
import java.net.InetAddress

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
