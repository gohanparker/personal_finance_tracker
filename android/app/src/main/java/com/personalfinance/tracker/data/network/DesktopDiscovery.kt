package com.personalfinance.tracker.data.network

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException

data class DiscoveredDesktop(
    val host: String,
    val apiPort: Int,
    val url: String,
    val name: String,
    val accountConfigured: Boolean,
)

object DiscoveryProtocol {
    const val DEFAULT_PORT = 8502
    const val REQUEST = "FINANCE_DISCOVER_V1"
    const val SERVICE = "personal-finance-tracker"
    const val API_VERSION = 1

    /**
     * Parses one UDP discovery reply. Returns null for replies that are not from
     * a compatible Personal Finance desktop API.
     */
    fun parseResponse(body: String, host: String): DiscoveredDesktop? {
        val cleanHost = host.trim()
        if (cleanHost.isEmpty()) return null
        return try {
            val json = JSONObject(body)
            if (json.optString("service") != SERVICE) return null
            if (json.optInt("api_version", -1) != API_VERSION) return null
            val port = json.optInt("api_port", -1)
            if (port !in 1..65535) return null
            val hostPart = if (cleanHost.contains(':')) "[$cleanHost]" else cleanHost
            DiscoveredDesktop(
                host = cleanHost,
                apiPort = port,
                url = "http://$hostPart:$port",
                name = json.optString("name").trim(),
                accountConfigured = json.optBoolean("account_configured", false),
            )
        } catch (exc: Exception) {
            null
        }
    }
}

/**
 * Finds the desktop API on the local Wi-Fi network by broadcasting
 * [DiscoveryProtocol.REQUEST] over UDP and waiting for a matching reply.
 */
class DesktopDiscovery(
    private val port: Int = DiscoveryProtocol.DEFAULT_PORT,
    private val timeoutMillis: Long = 2_500L,
    private val targetsProvider: (Int) -> List<InetSocketAddress> = ::defaultProbeTargets,
) {
    suspend fun discover(): DiscoveredDesktop? = discoverAll().firstOrNull()

    suspend fun discoverAll(): List<DiscoveredDesktop> = withContext(Dispatchers.IO) {
        discoverAllBlocking()
    }

    private fun discoverAllBlocking(): List<DiscoveredDesktop> {
        val socket = try {
            DatagramSocket(null)
        } catch (exc: Exception) {
            return emptyList()
        }
        try {
            socket.reuseAddress = true
            socket.broadcast = true
            socket.bind(InetSocketAddress(0))
            socket.soTimeout = RECEIVE_POLL_MILLIS
            val request = DiscoveryProtocol.REQUEST.toByteArray(Charsets.UTF_8)
            val targets = targetsProvider(port)
            if (targets.isEmpty()) return emptyList()
            val deadline = System.currentTimeMillis() + timeoutMillis
            var nextSendAt = 0L
            var sends = 0
            val buffer = ByteArray(1024)
            val discovered = LinkedHashMap<String, DiscoveredDesktop>()
            while (true) {
                val now = System.currentTimeMillis()
                if (now >= deadline) return discovered.values.toList()
                if (sends < MAX_SENDS && (sends == 0 || now >= nextSendAt)) {
                    for (target in targets) {
                        try {
                            socket.send(DatagramPacket(request, request.size, target))
                        } catch (exc: IOException) {
                            // Try the remaining broadcast targets.
                        }
                    }
                    sends++
                    nextSendAt = now + RESEND_INTERVAL_MILLIS
                }
                val packet = DatagramPacket(buffer, buffer.size)
                try {
                    socket.receive(packet)
                } catch (exc: SocketTimeoutException) {
                    continue
                } catch (exc: IOException) {
                    return discovered.values.toList()
                }
                val body = String(packet.data, packet.offset, packet.length, Charsets.UTF_8)
                val host = packet.address?.hostAddress ?: continue
                val result = DiscoveryProtocol.parseResponse(body, host)
                if (result != null) discovered.putIfAbsent(result.url, result)
            }
        } catch (exc: Exception) {
            return emptyList()
        } finally {
            try {
                socket.close()
            } catch (exc: Exception) {
                // Already closed.
            }
        }
    }

    companion object {
        private const val RECEIVE_POLL_MILLIS = 250
        private const val RESEND_INTERVAL_MILLIS = 650L
        private const val MAX_SENDS = 3
    }
}

private fun defaultProbeTargets(port: Int): List<InetSocketAddress> {
    val targets = LinkedHashSet<InetSocketAddress>()
    try {
        targets += InetSocketAddress(InetAddress.getByName("255.255.255.255"), port)
    } catch (exc: Exception) {
        // Fall back to interface broadcast addresses below.
    }
    try {
        val interfaces = NetworkInterface.getNetworkInterfaces() ?: return targets.toList()
        while (interfaces.hasMoreElements()) {
            val iface = interfaces.nextElement()
            if (!iface.isUp || iface.isLoopback) continue
            for (address in iface.interfaceAddresses) {
                val broadcast = address.broadcast
                if (broadcast is Inet4Address) {
                    targets += InetSocketAddress(broadcast, port)
                }
            }
        }
    } catch (exc: Exception) {
        // Keep whatever targets were collected so far.
    }
    return targets.toList()
}
