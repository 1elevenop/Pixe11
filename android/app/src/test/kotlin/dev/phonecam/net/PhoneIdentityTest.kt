package dev.phonecam.net

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.ProviderException
import java.security.UnrecoverableKeyException
import java.security.cert.X509Certificate

class PhoneIdentityTest {
    private val good: Pair<PrivateKey, X509Certificate> = KeyStore.getInstance("PKCS12").run {
        val password = "pixe11-test".toCharArray()
        load(PhoneIdentityTest::class.java.getResourceAsStream("/test-phone.p12"), password)
        getKey("phone", password) as PrivateKey to getCertificate("phone") as X509Certificate
    }
    /** Cannot sign with ECDSA. */
    private val unusable = KeyPairGenerator.getInstance("RSA").generateKeyPair().private to good.second

    private class Place(var entry: () -> Pair<PrivateKey, X509Certificate>?, val made: () -> Pair<PrivateKey, X509Certificate>?) :
        PhoneIdentity.KeyPlace {
        val calls = mutableListOf<String>()
        override fun read() = entry()
        override fun delete() { calls.add("delete"); entry = { null } }
        override fun make() { calls.add("make"); entry = made }
    }

    private val logs = mutableListOf<String>()
    private fun load(place: Place) = PhoneIdentity.load(place) { logs.add(it) }

    @Test fun aGoodKeyIsKept() {
        val place = Place({ good }, { null })
        assertArrayEquals(MessageDigest.getInstance("SHA-256").digest(good.second.encoded), load(place).fingerprint)
        assertTrue(place.calls.isEmpty())
        assertTrue(logs.isEmpty())
    }

    @Test fun theFirstStartMakesAKey() {
        val place = Place({ null }, { good })
        load(place)
        assertEquals(listOf("make"), place.calls)
        assertTrue(logs.isEmpty())
    }

    @Test fun anUnreadableOrUnusableKeyIsReplacedOnce() {
        for (entry in listOf({ throw UnrecoverableKeyException() }, { throw ProviderException() }, { unusable })) {
            logs.clear()
            val place = Place(entry) { good }
            load(place)
            assertEquals(listOf("delete", "make"), place.calls)
            assertEquals(2, logs.size)
        }
    }

    @Test fun aKeyStoreThatFailsForAMomentCostsNoPairing() {
        var first = true
        val place = Place({ if (first) { first = false; throw ProviderException() } else good }, { null })
        assertArrayEquals(MessageDigest.getInstance("SHA-256").digest(good.second.encoded), load(place).fingerprint)
        assertTrue(place.calls.isEmpty())
    }

    @Test fun aBadNewKeyIsNotReplacedAgain() {
        for (made in listOf({ unusable }, { null })) {
            val place = Place({ unusable }, made)
            try {
                load(place)
                fail()
            } catch (e: Exception) {
                assertFalse(e is NullPointerException)
            }
            assertEquals(listOf("delete", "make"), place.calls)
        }
    }
}
