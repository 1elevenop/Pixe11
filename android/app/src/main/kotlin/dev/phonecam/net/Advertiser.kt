package dev.phonecam.net

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.Handler
import android.os.Looper

/**
 * Advertises the stream server as `_phonecam._tcp` through NsdManager so the PC finds it without an IP.
 * [start] / [stop] are idempotent and may be called from any thread. A failed registration is retried
 * once after 2 s. NsdManager callbacks arrive on its own thread; all state is guarded by `this`.
 */
class Advertiser(ctx: Context, private val log: (String) -> Unit) {
    private val nsd = ctx.applicationContext.getSystemService(NsdManager::class.java)
    private val main = Handler(Looper.getMainLooper())

    private var current: Registration? = null   // guarded by this

    private inner class Registration(val port: Int, val name: String, val tls: Boolean) : NsdManager.RegistrationListener {
        var retried = false
        var registered = false
        var cancelled = false
        val retry = Runnable { register() }

        fun register() {
            val info = NsdServiceInfo().apply {
                serviceName = name
                serviceType = TYPE
                port = this@Registration.port
                if (tls) setAttribute("tls", "1")   // only a hint for the PC's list
            }
            try {
                nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, this)
            } catch (e: Exception) {
                log("NSD register threw: $e")
            }
        }

        override fun onServiceRegistered(info: NsdServiceInfo) {
            val unregisterNow = synchronized(this@Advertiser) {
                registered = true
                cancelled   // stop() raced ahead of the registration completing
            }
            log("NSD registered as '${info.serviceName}' on port $port")
            if (unregisterNow) unregister()
        }

        override fun onRegistrationFailed(info: NsdServiceInfo, errorCode: Int) {
            val again = synchronized(this@Advertiser) {
                if (cancelled || retried) false else { retried = true; true }
            }
            log("NSD registration failed ($errorCode)${if (again) "; retrying in 2 s" else ""}")
            if (again) main.postDelayed(retry, RETRY_MS)
        }

        override fun onServiceUnregistered(info: NsdServiceInfo) = log("NSD unregistered")

        override fun onUnregistrationFailed(info: NsdServiceInfo, errorCode: Int) =
            log("NSD unregistration failed ($errorCode)")

        fun unregister() {
            try {
                nsd.unregisterService(this)
            } catch (e: Exception) {
                log("NSD unregister threw: $e")   // e.g. listener not registered
            }
        }
    }

    fun start(port: Int, tls: Boolean, name: String = Build.MODEL) {
        val reg = synchronized(this) {
            if (current != null) return
            Registration(port, name, tls).also { current = it }
        }
        reg.register()
    }

    fun stop() {
        val reg = synchronized(this) {
            val r = current ?: return
            current = null
            r.cancelled = true
            main.removeCallbacks(r.retry)
            r.takeIf { it.registered }
        }
        reg?.unregister()   // if registration is still pending, onServiceRegistered unregisters it
    }

    private companion object {
        const val TYPE = "_phonecam._tcp"
        const val RETRY_MS = 2000L
    }
}
