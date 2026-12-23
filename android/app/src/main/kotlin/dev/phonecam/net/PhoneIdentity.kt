package dev.phonecam.net

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.math.BigInteger
import java.net.Socket
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Principal
import java.security.PrivateKey
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Date
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509ExtendedKeyManager
import javax.security.auth.x500.X500Principal

/**
 * Who this phone is for the PCs: a key with a self-signed certificate. [fingerprint] (`F`) is the SHA-256 of
 * the DER certificate; a PC compares only that, not the names and dates.
 *
 * [newContext] makes a new [SSLContext] for each connection: a shared one resumes TLS 1.2 sessions.
 */
class PhoneIdentity(private val newContext: () -> SSLContext, val fingerprint: ByteArray) {

    /**
     * The server side of TLS over the connected [socket], no byte of which was read yet. The caller starts the
     * handshake, and closes [socket] before the returned one: SSLSocket.close() can wait for a blocked write.
     */
    fun wrap(socket: Socket): SSLSocket {
        val tls = newContext().socketFactory
            .createSocket(socket, socket.inetAddress.hostAddress, socket.port, true) as SSLSocket
        tls.useClientMode = false
        // Set explicitly: the platform's defaults also take CBC ciphers.
        tls.enabledProtocols = tls.supportedProtocols.filter { it == "TLSv1.2" || it == "TLSv1.3" }.toTypedArray()
        tls.enabledCipherSuites = tls.supportedCipherSuites.filter(::cipherAllowed).toTypedArray()
        return tls
    }

    private fun cipherAllowed(name: String): Boolean =
        name.startsWith("TLS_AES_") || name.startsWith("TLS_CHACHA20_") ||
            (name.startsWith("TLS_ECDHE_ECDSA_") && ("GCM" in name || "CHACHA20" in name))

    companion object {
        private const val ALIAS = "pixe11-tls-1"
        private const val STORE = "AndroidKeyStore"
        private const val NOT_AFTER_MS = 2461449600000L   // 2048-01-01; PCs ignore it

        /** This phone's identity; makes the key the first time. Slow then, so not on the main thread. */
        fun load(): PhoneIdentity {
            val store = KeyStore.getInstance(STORE).apply { load(null) }
            if (store.getKey(ALIAS, null) == null || store.getCertificate(ALIAS) == null) makeKey()
            val key = store.getKey(ALIAS, null) as PrivateKey
            val certificate = store.getCertificate(ALIAS) as X509Certificate
            val keys = OneKey(key, certificate)
            return PhoneIdentity(
                { SSLContext.getInstance("TLS").apply { init(arrayOf(keys), null, null) } },
                MessageDigest.getInstance("SHA-256").digest(certificate.encoded),
            )
        }

        private fun makeKey() {
            val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_NONE, KeyProperties.DIGEST_SHA256)
                .setCertificateSubject(X500Principal("CN=Pixe11"))
                .setCertificateSerialNumber(BigInteger.ONE)
                .setCertificateNotBefore(Date(0))
                .setCertificateNotAfter(Date(NOT_AFTER_MS))
                .build()
            KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, STORE).run {
                initialize(spec)
                generateKeyPair()
            }
        }
    }

    /** Always the phone's one key. The platform asks for it as EC, EC_EC or ECDSA, by TLS version. */
    private class OneKey(private val key: PrivateKey, private val certificate: X509Certificate) : X509ExtendedKeyManager() {
        private fun alias(type: String?) = if (type == "EC" || type == "EC_EC" || type == "ECDSA") ALIAS else null
        override fun chooseServerAlias(type: String?, issuers: Array<out Principal>?, socket: Socket?) = alias(type)
        override fun chooseEngineServerAlias(type: String?, issuers: Array<out Principal>?, engine: SSLEngine?) = alias(type)
        override fun getServerAliases(type: String?, issuers: Array<out Principal>?) = alias(type)?.let { arrayOf(it) }
        override fun getCertificateChain(alias: String?) = arrayOf(certificate)
        override fun getPrivateKey(alias: String?) = key
        override fun getClientAliases(type: String?, issuers: Array<out Principal>?): Array<String>? = null
        override fun chooseClientAlias(types: Array<out String>?, issuers: Array<out Principal>?, socket: Socket?): String? = null
    }
}
