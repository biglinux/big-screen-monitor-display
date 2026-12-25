package br.com.biglinux.bigscreen

import br.com.biglinux.bigscreen.Trust.Proof
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Whom the phone believes: no answer without a proof replaces a stored key or certificate. */
class TrustTest {
    private fun proof(ticket: Boolean = false, mayPair: Boolean = false, knownThere: Boolean = true,
                      hasToken: Boolean = true, pinned: Boolean = true, cable: Boolean = false) =
        Trust.proof(ticket, mayPair, knownThere, hasToken, pinned, cable)

    @Test
    fun anotherCertificateIsRefused() {
        assertTrue(Trust.certificateHolds("A", "A"))
        assertFalse(Trust.certificateHolds("A", "B"))
        assertTrue(Trust.certificateHolds("A", ""))        // USB cable
        assertTrue(Trust.certificateHolds("", "A"))        // the first time
        assertTrue(Trust.certificateHolds(null, "A"))
    }

    @Test
    fun pairedPhonesUseTheirToken() {
        assertEquals(Proof.TOKEN, proof())
        assertEquals(Proof.TOKEN, proof(cable = true, pinned = false))
        assertEquals(Proof.TOKEN, proof(cable = true, mayPair = true))
        assertEquals(Proof.TICKET, proof(ticket = true, mayPair = true))
        assertEquals(Proof.TICKET, proof(ticket = true, mayPair = true, knownThere = false, hasToken = false))
    }

    @Test
    fun aTokenWithoutAPinIsNeverUsedOverTheNetwork() {
        assertEquals(Proof.CODES, proof(pinned = false))
        assertEquals(Proof.CODES, proof(pinned = false, mayPair = true))
    }

    @Test
    fun forgottenPhonesPairOnlyWhenAsked() {
        assertEquals(Proof.NONE, proof(knownThere = false))
        assertEquals(Proof.CODES, proof(knownThere = false, mayPair = true))
        assertEquals(Proof.CODES, proof(knownThere = false, mayPair = true, hasToken = false, cable = true))
        // Whatever answers on the cable with the id of a paired computer cannot start a new pairing.
        assertEquals(Proof.NONE, proof(knownThere = false, mayPair = true, cable = true))
        assertEquals(Proof.CODES, proof(hasToken = false))
    }

    @Test
    fun onlyAProvenComputerReplacesWhatIsStoredOverTheCable() {
        fun cable(pin: String, announced: String, hasToken: Boolean, newToken: Boolean, proven: Boolean) =
            Trust.pinAfter(if (newToken) Proof.CODES else Proof.TOKEN, hasToken, pin, "", announced, hasToken, newToken,
                proven)
        assertNull(cable("A", "B", hasToken = true, newToken = false, proven = false))
        assertNull(cable("A", "A", hasToken = true, newToken = true, proven = false))
        assertNull(cable("", "B", hasToken = true, newToken = false, proven = false))
        assertNull(cable("A", "B", hasToken = false, newToken = true, proven = false))
        assertEquals("B", cable("", "B", hasToken = true, newToken = false, proven = true))
        assertEquals("B", cable("", "B", hasToken = false, newToken = true, proven = false))
        // A computer from before the proof existed: nothing new is stored.
        assertEquals("A", cable("A", "", hasToken = true, newToken = false, proven = false))
        assertEquals("", cable("", "", hasToken = false, newToken = true, proven = false))
    }

    private fun network(proof: Proof, knownThere: Boolean, pin: String = "", hasToken: Boolean = true,
                        proven: Boolean = false) =
        Trust.pinAfter(proof, knownThere, pin, "A", "B", hasToken, newToken = proof != Proof.TOKEN, proven = proven)

    @Test
    fun theCertificateSeenIsTheOneStoredOverTheNetwork() {
        assertEquals("A", network(Proof.TOKEN, knownThere = true, pin = "A"))
        assertEquals("A", network(Proof.TICKET, knownThere = true, pin = "A"))      // an older computer proves nothing
        assertEquals("A", network(Proof.TICKET, knownThere = false, hasToken = false))
        assertEquals("A", network(Proof.CODES, knownThere = true, hasToken = false))
    }

    @Test
    fun aTokenWithoutAPinIsReplacedOnlyWithAProof() {
        assertNull(network(Proof.CODES, knownThere = true))
        assertEquals("A", network(Proof.CODES, knownThere = true, proven = true))
        assertNull(network(Proof.TICKET, knownThere = true))
        assertNull(network(Proof.TICKET, knownThere = false))
        assertEquals("A", network(Proof.TICKET, knownThere = true, proven = true))
        // The computer forgot this phone: the person chose to pair and compared the codes.
        assertEquals("A", network(Proof.CODES, knownThere = false))
    }
}
