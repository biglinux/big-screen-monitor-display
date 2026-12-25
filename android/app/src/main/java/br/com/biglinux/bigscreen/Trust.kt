package br.com.biglinux.bigscreen

/**
 * Whom the phone believes (plain JVM, unit-tested): whether the computer that answered is the
 * stored one, how to prove to it who we are, and when its answer may replace the stored token
 * or certificate fingerprint (the pin). Fingerprints are base64url; "" means none.
 */
object Trust {
    enum class Proof { TOKEN, TICKET, CODES, NONE }

    /** [seen] is the certificate of this connection: "" on the USB cable, which has no TLS. */
    fun certificateHolds(pin: String?, seen: String): Boolean = pin.isNullOrEmpty() || seen.isEmpty() || pin == seen

    /**
     * How to identify this phone. [knownThere]: the computer says it knows it; [mayPair]: the
     * person chose to pair, not only to connect. Over the network the token is never used
     * without a pin: whoever is in between would just pass the proof on.
     */
    fun proof(ticket: Boolean, mayPair: Boolean, knownThere: Boolean, hasToken: Boolean, pinned: Boolean,
              cable: Boolean): Proof = when {
        ticket -> Proof.TICKET
        knownThere && hasToken && (cable || pinned) -> Proof.TOKEN
        knownThere -> Proof.CODES
        // On the cable this computer cannot prove that it is the paired one, or that it forgot us.
        !mayPair || hasToken && cable -> Proof.NONE
        else -> Proof.CODES
    }

    /**
     * The pin to store after WELCOME, or null when the answer must be refused. [proven]: the
     * computer knows the stored token. Over the network the pin vouches for [seen], and so does
     * the person who compared the codes when the computer does not know this phone. A token
     * without a pin is replaced only by a computer that proves it when that computer says it
     * knows this phone, or when a link brought us there: its fingerprint is the link's word.
     * Over the cable only the proof lets anything stored be replaced.
     */
    fun pinAfter(proof: Proof, knownThere: Boolean, pin: String, seen: String, announced: String,
                 hasToken: Boolean, newToken: Boolean, proven: Boolean): String? {
        if (seen.isNotEmpty()) {
            val mustProve = hasToken && pin.isEmpty() && (knownThere || proof == Proof.TICKET)
            return if (mustProve && !proven) null else seen
        }
        val newPin = announced.isNotEmpty() && announced != pin
        val accepted = if (hasToken) proven || !newToken && !newPin else pin.isEmpty() || !newPin
        return if (accepted) announced.ifEmpty { pin } else null
    }
}
