package com.animaldetector.learning

import java.io.ByteArrayOutputStream

/**
 * Minimal MQTT 3.1.1 packet encoding — pure Kotlin (no Android, no sockets)
 * so the wire format is JVM-unit-testable. The client needs: CONNECT,
 * PUBLISH (QoS 1), SUBSCRIBE, PINGREQ, DISCONNECT, and parsing
 * CONNACK/PUBACK/SUBACK/incoming PUBLISH (for the contract-v2 ack wait).
 */
object MqttPackets {

    /** MQTT variable-length encoding of the remaining-length field (1-4 bytes). */
    fun encodeRemainingLength(length: Int): ByteArray {
        require(length in 0..268_435_455) { "remaining length out of range" }
        val out = ByteArrayOutputStream()
        var v = length
        do {
            var b = v % 128
            v /= 128
            if (v > 0) b = b or 0x80
            out.write(b)
        } while (v > 0)
        return out.toByteArray()
    }

    fun decodeRemainingLength(bytes: ByteArray, offset: Int = 0): Pair<Int, Int> {
        var multiplier = 1
        var value = 0
        var i = offset
        while (true) {
            if (i >= bytes.size) throw IllegalArgumentException("truncated remaining length")
            val b = bytes[i].toInt() and 0xFF
            value += (b and 0x7F) * multiplier
            i++
            if (b and 0x80 == 0) break
            multiplier *= 128
            if (multiplier > 128 * 128 * 128) throw IllegalArgumentException("malformed remaining length")
        }
        return value to (i - offset)
    }

    private fun utf8(s: String): ByteArray {
        val b = s.toByteArray(Charsets.UTF_8)
        require(b.size <= 0xFFFF) { "string too long" }
        return byteArrayOf((b.size shr 8).toByte(), (b.size and 0xFF).toByte()) + b
    }

    private fun packet(typeAndFlags: Int, body: ByteArray): ByteArray =
        byteArrayOf(typeAndFlags.toByte()) + encodeRemainingLength(body.size) + body

    /** CONNECT for MQTT 3.1.1 ("MQTT", level 4). Username/password optional, clean session. */
    fun buildConnect(
        clientId: String,
        username: String? = null,
        password: String? = null,
        keepAliveSeconds: Int = 60,
        cleanSession: Boolean = true
    ): ByteArray {
        val variableHeader = ByteArrayOutputStream().apply {
            write(utf8("MQTT"))
            write(4) // protocol level 3.1.1
            var flags = 0
            if (cleanSession) flags = flags or 0x02
            if (!username.isNullOrEmpty()) flags = flags or 0x80
            if (!password.isNullOrEmpty()) flags = flags or 0x40
            write(flags)
            write((keepAliveSeconds shr 8) and 0xFF)
            write(keepAliveSeconds and 0xFF)
        }.toByteArray()
        val payload = ByteArrayOutputStream().apply {
            write(utf8(clientId))
            if (!username.isNullOrEmpty()) write(utf8(username))
            if (!password.isNullOrEmpty()) write(utf8(password))
        }.toByteArray()
        return packet(0x10, variableHeader + payload)
    }

    /** PUBLISH. QoS 1 carries a packet identifier; QoS 0 does not. */
    fun buildPublish(
        topic: String,
        payload: ByteArray,
        packetId: Int,
        qos: Int = 1,
        retain: Boolean = false
    ): ByteArray {
        require(qos in 0..1) { "only QoS 0/1 supported" }
        if (qos == 1) require(packetId in 1..0xFFFF) { "packet id out of range" }
        var flags = qos shl 1
        if (retain) flags = flags or 0x01
        val body = ByteArrayOutputStream().apply {
            write(utf8(topic))
            if (qos == 1) {
                write((packetId shr 8) and 0xFF)
                write(packetId and 0xFF)
            }
            write(payload)
        }.toByteArray()
        return packet(0x30 or flags, body)
    }

    fun buildPingReq(): ByteArray = byteArrayOf(0xC0.toByte(), 0x00)
    fun buildDisconnect(): ByteArray = byteArrayOf(0xE0.toByte(), 0x00)

    /** SUBSCRIBE for a single topic filter at the requested QoS. */
    fun buildSubscribe(topic: String, packetId: Int, qos: Int = 1): ByteArray {
        require(packetId in 1..0xFFFF) { "packet id out of range" }
        require(qos in 0..1) { "only QoS 0/1 supported" }
        val body = ByteArrayOutputStream().apply {
            write((packetId shr 8) and 0xFF)
            write(packetId and 0xFF)
            write(utf8(topic))
            write(qos)
        }.toByteArray()
        return packet(0x82, body) // SUBSCRIBE with reserved flags 0010
    }

    /** PUBACK for a QoS 1 PUBLISH we received. */
    fun buildPubAck(packetId: Int): ByteArray {
        require(packetId in 1..0xFFFF) { "packet id out of range" }
        return byteArrayOf(0x40, 0x02, (packetId shr 8).toByte(), (packetId and 0xFF).toByte())
    }

    /** Packet type = high nibble of the fixed header's first byte. */
    fun packetType(firstByte: Int): Int = (firstByte shr 4) and 0x0F

    /** QoS bits of a fixed header's first byte (PUBLISH). */
    fun packetQos(firstByte: Int): Int = (firstByte shr 1) and 0x03

    const val CONNACK = 2
    const val PUBLISH = 3
    const val PUBACK = 4
    const val SUBACK = 9
    const val PINGRESP = 13

    /** A parsed incoming PUBLISH: topic, payload, and its packet id (QoS>0). */
    data class IncomingPublish(val topic: String, val payload: ByteArray, val packetId: Int?)

    /**
     * Parse a PUBLISH packet body (the bytes after the fixed header).
     * [firstByte] supplies the QoS bits, which decide whether a packet
     * identifier sits between the topic and the payload.
     */
    fun parsePublish(firstByte: Int, body: ByteArray): IncomingPublish {
        require(packetType(firstByte) == PUBLISH) { "not a PUBLISH packet" }
        require(body.size >= 2) { "PUBLISH too short" }
        val topicLen = ((body[0].toInt() and 0xFF) shl 8) or (body[1].toInt() and 0xFF)
        require(body.size >= 2 + topicLen) { "PUBLISH topic truncated" }
        val topic = String(body, 2, topicLen, Charsets.UTF_8)
        var offset = 2 + topicLen
        val packetId = if (packetQos(firstByte) > 0) {
            require(body.size >= offset + 2) { "PUBLISH packet id truncated" }
            val id = ((body[offset].toInt() and 0xFF) shl 8) or (body[offset + 1].toInt() and 0xFF)
            offset += 2
            id
        } else null
        return IncomingPublish(topic, body.copyOfRange(offset, body.size), packetId)
    }

    /** Packet identifier from a SUBACK body (2 bytes, big-endian, same shape as PUBACK). */
    fun subAckPacketId(body: ByteArray): Int = pubAckPacketId(body)

    /** Granted-QoS / failure byte of a SUBACK body (0x80 = failure). */
    fun subAckGranted(body: ByteArray): Int {
        require(body.size >= 3) { "SUBACK too short" }
        return body[2].toInt() and 0xFF
    }

    /** CONNACK return code: body byte 1 (0 = accepted). Input = full packet after fixed header byte 0 handling is caller's job; here: the CONNACK body bytes. */
    fun connAckReturnCode(body: ByteArray): Int {
        require(body.size >= 2) { "CONNACK too short" }
        return body[1].toInt() and 0xFF
    }

    /** Packet identifier from a PUBACK body (2 bytes, big-endian). */
    fun pubAckPacketId(body: ByteArray): Int {
        require(body.size >= 2) { "PUBACK too short" }
        return ((body[0].toInt() and 0xFF) shl 8) or (body[1].toInt() and 0xFF)
    }
}
