package com.animaldetector.learning

import java.io.InputStream
import java.io.OutputStream
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.SecureRandom
import javax.net.ssl.SSLSocketFactory

/**
 * Minimal MQTT 3.1.1 client, built on MqttPackets. QoS 1 publishes wait
 * for the matching PUBACK (with timeout). v2 adds SUBSCRIBE + waiting
 * for an incoming PUBLISH: the send flow subscribes to a lesson's ack
 * topic BEFORE publishing and then waits for the add-on's filing ack —
 * a broker PUBACK alone never settles a lesson. All calls are blocking;
 * use from a background thread. Credentials are never logged.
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

    private fun freshPacketId(): Int {
        val id = nextPacketId
        nextPacketId = if (nextPacketId >= 0xFFFF) 1 else nextPacketId + 1
        return id
    }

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
        val (type, _, body) = readPacket()
        if (type != MqttPackets.CONNACK) throw IllegalStateException("expected CONNACK, got type $type")
        val rc = MqttPackets.connAckReturnCode(body)
        if (rc != 0) throw IllegalStateException("MQTT broker refused connection (CONNACK rc=$rc)")
    }

    /** Subscribe at QoS 1 and wait for the matching SUBACK. Throws on refusal/timeout.
     *  Incoming publishes met while waiting are PUBACKed as always;
     *  with [onPublish] they are also handed to the caller (the
     *  teach sync's collect step — retained messages can arrive
     *  while later subscriptions are still being set up). */
    fun subscribe(topic: String, onPublish: ((MqttPackets.IncomingPublish) -> Unit)? = null) {
        val out = output ?: throw IllegalStateException("not connected")
        val id = freshPacketId()
        write(MqttPackets.buildSubscribe(topic, id, qos = 1))
        out.flush()
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val (type, first, body) = try {
                readPacket()
            } catch (e: SocketTimeoutException) {
                continue
            }
            when (type) {
                MqttPackets.SUBACK -> {
                    if (MqttPackets.subAckPacketId(body) != id) continue
                    if (MqttPackets.subAckGranted(body) == 0x80) {
                        throw IllegalStateException("broker refused the subscription to $topic")
                    }
                    return
                }
                MqttPackets.PUBLISH -> dispatchPublish(first, body, onPublish)
                else -> Unit
            }
        }
        throw IllegalStateException("SUBACK timeout for $topic")
    }

    /** Publish QoS 1 and wait for PUBACK with the matching packet id. Throws on timeout/refusal. */
    fun publishQos1(
        topic: String,
        payload: ByteArray,
        retain: Boolean = false,
        onPublish: ((MqttPackets.IncomingPublish) -> Unit)? = null
    ) {
        val out = output ?: throw IllegalStateException("not connected")
        val id = freshPacketId()
        write(MqttPackets.buildPublish(topic, payload, id, qos = 1, retain = retain))
        out.flush()
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val (type, first, body) = try {
                readPacket()
            } catch (e: SocketTimeoutException) {
                continue
            }
            when (type) {
                MqttPackets.PUBACK -> {
                    if (MqttPackets.pubAckPacketId(body) == id) return
                    // PUBACK for another packet: keep waiting.
                }
                MqttPackets.PUBLISH -> dispatchPublish(first, body, onPublish)
                MqttPackets.PINGRESP -> Unit // keep waiting
                else -> Unit // ignore anything else
            }
        }
        throw IllegalStateException("PUBACK timeout for packet $id")
    }

    /**
     * Pump step for session-style users (the teach sync): wait up to
     * [waitMs] for the next incoming PUBLISH and return it (PUBACKed
     * first when QoS 1). Non-PUBLISH packets are consumed silently;
     * null means the wait elapsed with no publish. Blocking; use from
     * a background thread.
     */
    fun nextPublish(waitMs: Long): MqttPackets.IncomingPublish? {
        val deadline = System.currentTimeMillis() + waitMs
        while (System.currentTimeMillis() < deadline) {
            val (type, first, body) = try {
                readPacket()
            } catch (e: SocketTimeoutException) {
                continue
            }
            if (type == MqttPackets.PUBLISH) {
                val msg = MqttPackets.parsePublish(first, body)
                ackIfNeeded(first, body)
                return msg
            }
        }
        return null
    }

    /** PUBACK an incoming publish, then hand it to [onPublish] if given. */
    private fun dispatchPublish(
        firstByte: Int,
        body: ByteArray,
        onPublish: ((MqttPackets.IncomingPublish) -> Unit)?
    ) {
        if (onPublish == null) {
            ackIfNeeded(firstByte, body)
            return
        }
        val msg = try {
            MqttPackets.parsePublish(firstByte, body)
        } catch (e: Exception) {
            return
        }
        ackIfNeeded(firstByte, body)
        onPublish(msg)
    }

    /**
     * Wait up to [waitMs] for a PUBLISH on exactly [topic]; returns its
     * payload, or null on timeout. Socket read timeouts are retried
     * until the deadline — the connection stays usable either way.
     */
    fun awaitPublish(topic: String, waitMs: Long): ByteArray? {
        val deadline = System.currentTimeMillis() + waitMs
        while (System.currentTimeMillis() < deadline) {
            val (type, first, body) = try {
                readPacket()
            } catch (e: SocketTimeoutException) {
                continue
            }
            if (type == MqttPackets.PUBLISH) {
                val msg = MqttPackets.parsePublish(first, body)
                ackIfNeeded(first, body)
                if (msg.topic == topic) return msg.payload
            }
        }
        return null
    }

    /** QoS 1 deliveries to us must be PUBACKed, or the broker redelivers. */
    private fun ackIfNeeded(firstByte: Int, body: ByteArray) {
        if (MqttPackets.packetType(firstByte) != MqttPackets.PUBLISH) return
        if (MqttPackets.packetQos(firstByte) != 1) return
        val msg = try { MqttPackets.parsePublish(firstByte, body) } catch (e: Exception) { return }
        val id = msg.packetId ?: return
        try { write(MqttPackets.buildPubAck(id)) } catch (e: Exception) { /* best effort */ }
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

    /** Reads one MQTT packet: returns Triple(packetType, fixedHeaderFirstByte, body). */
    private fun readPacket(): Triple<Int, Int, ByteArray> {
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
        return Triple(MqttPackets.packetType(first), first, body)
    }
}
