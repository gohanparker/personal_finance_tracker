package com.personalfinance.tracker.data.network

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import kotlin.concurrent.thread

class DiscoveryProtocolTest {
    private val validReply = """
        {
          "service": "personal-finance-tracker",
          "api_version": 1,
          "api_port": 8502,
          "account_configured": true,
          "name": "DESKTOP-HOME"
        }
    """.trimIndent()

    @Test
    fun parseResponseAcceptsValidReply() {
        val result = DiscoveryProtocol.parseResponse(validReply, "192.168.0.8")

        assertNotNull(result)
        val desktop = result!!
        assertEquals("192.168.0.8", desktop.host)
        assertEquals(8502, desktop.apiPort)
        assertEquals("http://192.168.0.8:8502", desktop.url)
        assertEquals("DESKTOP-HOME", desktop.name)
        assertTrue(desktop.accountConfigured)
    }

    @Test
    fun parseResponseUsesDefaultsForOptionalFieldsAndCustomPort() {
        val result = DiscoveryProtocol.parseResponse(
            """{"service":"personal-finance-tracker","api_version":1,"api_port":9000}""",
            "10.0.0.5",
        )

        assertNotNull(result)
        val desktop = result!!
        assertEquals("http://10.0.0.5:9000", desktop.url)
        assertEquals("", desktop.name)
        assertFalse(desktop.accountConfigured)
    }

    @Test
    fun parseResponseBracketsIpv6Hosts() {
        val result = DiscoveryProtocol.parseResponse(validReply, "fe80::1")

        assertNotNull(result)
        assertEquals("http://[fe80::1]:8502", result!!.url)
    }

    @Test
    fun parseResponseRejectsForeignOrMalformedReplies() {
        assertNull(DiscoveryProtocol.parseResponse("not json", "192.168.0.8"))
        assertNull(DiscoveryProtocol.parseResponse("{}", "192.168.0.8"))
        assertNull(DiscoveryProtocol.parseResponse(validReply, ""))
        assertNull(DiscoveryProtocol.parseResponse(validReply, "   "))
        assertNull(
            DiscoveryProtocol.parseResponse(
                """{"service":"something-else","api_version":1,"api_port":8502}""",
                "192.168.0.8",
            ),
        )
        assertNull(
            DiscoveryProtocol.parseResponse(
                """{"service":"personal-finance-tracker","api_version":2,"api_port":8502}""",
                "192.168.0.8",
            ),
        )
        assertNull(
            DiscoveryProtocol.parseResponse(
                """{"service":"personal-finance-tracker","api_version":1}""",
                "192.168.0.8",
            ),
        )
        assertNull(
            DiscoveryProtocol.parseResponse(
                """{"service":"personal-finance-tracker","api_version":1,"api_port":0}""",
                "192.168.0.8",
            ),
        )
        assertNull(
            DiscoveryProtocol.parseResponse(
                """{"service":"personal-finance-tracker","api_version":1,"api_port":70000}""",
                "192.168.0.8",
            ),
        )
    }

    @Test
    fun discoveryReceivesReplyFromLocalResponder() = runBlocking {
        val server = DatagramSocket(0, InetAddress.getByName("127.0.0.1"))
        val worker = thread(isDaemon = true, name = "discovery-test-responder") {
            try {
                val buffer = ByteArray(256)
                val packet = DatagramPacket(buffer, buffer.size)
                server.receive(packet)
                val request = String(packet.data, packet.offset, packet.length, Charsets.UTF_8)
                if (request == DiscoveryProtocol.REQUEST) {
                    val reply = """
                        {"service":"personal-finance-tracker","api_version":1,"api_port":8502,"account_configured":false,"name":"Test Laptop"}
                    """.trimIndent().toByteArray(Charsets.UTF_8)
                    server.send(DatagramPacket(reply, reply.size, packet.address, packet.port))
                }
            } catch (exc: Exception) {
                // The socket is closed when the test finishes.
            }
        }
        try {
            val discovery = DesktopDiscovery(
                port = server.localPort,
                timeoutMillis = 1_500L,
                targetsProvider = { port ->
                    listOf(InetSocketAddress(InetAddress.getByName("127.0.0.1"), port))
                },
            )

            val found = discovery.discover()

            assertNotNull(found)
            val desktop = found!!
            assertEquals("127.0.0.1", desktop.host)
            assertEquals(8502, desktop.apiPort)
            assertEquals("http://127.0.0.1:8502", desktop.url)
            assertEquals("Test Laptop", desktop.name)
            assertFalse(desktop.accountConfigured)
        } finally {
            server.close()
            worker.join(1_000)
        }
    }

    @Test
    fun discoveryReturnsNullWhenNobodyAnswers() = runBlocking {
        val silent = DatagramSocket(0, InetAddress.getByName("127.0.0.1"))
        try {
            val discovery = DesktopDiscovery(
                port = silent.localPort,
                timeoutMillis = 300L,
                targetsProvider = { port ->
                    listOf(InetSocketAddress(InetAddress.getByName("127.0.0.1"), port))
                },
            )
            val startedAt = System.currentTimeMillis()

            val found = discovery.discover()

            assertNull(found)
            assertTrue(System.currentTimeMillis() - startedAt < 2_000L)
        } finally {
            silent.close()
        }
    }
}
