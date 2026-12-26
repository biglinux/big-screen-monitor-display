package br.com.biglinux.bigscreen

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Answers to the search on the local network. */
class DiscoveryTest {
    private val id = "0123456789abcdef0123456789abcdef"

    private fun answer(nonce: String, prefix: String = "BSMD!1", server: String = id, proto: Int = 1) =
        """$prefix{"proto":$proto,"server_id":"$server","name":"PC","port":7800,"fp":"F","pairing":true,"nonce":"$nonce"}"""
            .toByteArray(Charsets.UTF_8)

    @Test
    fun anAnswerToThisSearchIsRead() {
        assertEquals(Found(id, "PC", "192.168.0.2", 7800, "F", true),
            Discovery.parse(answer("abc123"), "192.168.0.2", "abc123"))
    }

    @Test
    fun otherAnswersAreIgnored() {
        assertNull(Discovery.parse(answer("other"), "192.168.0.2", "abc123"))
        assertNull(Discovery.parse(answer("abc123", prefix = "HTTP/1"), "192.168.0.2", "abc123"))
        assertNull(Discovery.parse(answer("abc123", server = "short"), "192.168.0.2", "abc123"))
        assertNull(Discovery.parse(answer("abc123", proto = 2), "192.168.0.2", "abc123"))
        assertNull(Discovery.parse("BSMD!1{".toByteArray(), "192.168.0.2", "abc123"))
    }
}
