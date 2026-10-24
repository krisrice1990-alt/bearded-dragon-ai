package com.animaldetector.learning

import java.io.InputStream
import java.io.OutputStream
import java.net.Socket
import java.security.SecureRandom
import javax.net.ssl.SSLSocketFactory

/**
 * Minimal MQTT 3.1.1 publish-only client, built on MqttPackets.
 * QoS 1 publishes wait for the matching PUBACK (with timeout) — a record is
 * only ever marked acked after that PUBACK arrives. All calls are blocking;
 * use from a background thread. Credentials come from Settings and are
 * never logged.
 */
class MqttClient(
    private val host: String,
    private val port: Int,
    private val useTls: Boolean,
    private val username: String?,
    private val password: String?,
    private val timeoutMs: Int = 10_000
) : AutoCloseable {

    private var socket: Socket? = null
    private var input: InputStream? = null
    private var output: OutputStream? = null
    private var nextPacketId = 1

    fun connect() {
        val raw = Socket()
        raw.connect(java.net.InetSocketAddress(host, port), timeoutMs)
        raw.soTimeout = timeoutMs
        socket = if (useTls) {
            val tls = (SSLSocketFactory.getDefault() as SSLSocketFactory)
                .createSocket(raw, host, port, true) as javax.net.ssl.SSLSocket
            tls.startHandshake()
            tls
        } else raw
        input = socket!!.getInputStream()
        output = socket!!.getOutputStream()
        val clientId = "learning_app_" + SecureRandom().nextInt(0xFFFFFF).toString(16)
        write(MqttPackets.buildConnect(clientId, username, password, keepAliveSeconds = 60))
        val (type, body) = readPacket()
        if (type != MqttPackets.CONNACK) throw IllegalStateException("expected CONNACK, got type $type")
        val rc = MqttPackets.connAckReturnCode(body)
        if (rc != 0) throw IllegalStateException("MQTT broker refused connection (CONNACK rc=$rc)")
    }

    /** Publish QoS 1 and wait for PUBACK with the matching packet id. Throws on timeout/refusal. */
    fun publishQos1(topic: String, payload: ByteArray, retain: Boolean = false) {
        val out = output ?: throw IllegalStateException("not connected")
        val id = nextPacketId
        nextPacketId = if (nextPacketId >= 0xFFFF) 1 else nextPacketId + 1
        write(MqttPackets.buildPublish(topic, payload, id, qos = 1, retain = retain))
        out.flush()
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val (type, body) = readPacket()
            when (type) {
                MqttPackets.PUBACK -> {
                    if (MqttPackets.pubAckPacketId(body) == id) return
                    // PUBACK for another packet: keep waiting.
                }
                MqttPackets.PINGRESP -> Unit // keep waiting
                else -> Unit // ignore anything else in publish-only mode
            }
        }
        throw IllegalStateException("PUBACK timeout for packet $id")
    }

    fun ping() {
        write(MqttPackets.buildPingReq())
    }

    override fun close() {
        try { output?.let { it.write(MqttPackets.buildDisconnect()); it.flush() } } catch (e: Exception) { /* best effort */ }
        try { socket?.close() } catch (e: Exception) { /* best effort */ }
        socket = null; input = null; output = null
    }

    private fun write(bytes: ByteArray) {
        val out = output ?: throw IllegalStateException("not connected")
        out.write(bytes)
        out.flush()
    }

    /** Reads one MQTT packet: returns (packetType, bodyAfterVariableHeader parsing left to callers for PUBACK/CONNACK-style fixed bodies). */
    private fun readPacket(): Pair<Int, ByteArray> {
        val inp = input ?: throw IllegalStateException("not connected")
        val first = inp.read()
        if (first < 0) throw IllegalStateException("broker closed the connection")
        // Remaining length: variable-length encoding, read byte by byte.
        var value = 0
        var multiplier = 1
        var headerLen = 0
        while (true) {
            val b = inp.read()
            if (b < 0) throw IllegalStateException("broker closed mid-packet")
            value += (b and 0x7F) * multiplier
            headerLen++
            if (b and 0x80 == 0) break
            multiplier *= 128
            if (headerLen > 4) throw IllegalStateException("malformed remaining length")
        }
        val body = ByteArray(value)
        var read = 0
        while (read < value) {
            val n = inp.read(body, read, value - read)
            if (n < 0) throw IllegalStateException("broker closed mid-packet")
            read += n
        }
        return MqttPackets.packetType(first) to body
    }
}
