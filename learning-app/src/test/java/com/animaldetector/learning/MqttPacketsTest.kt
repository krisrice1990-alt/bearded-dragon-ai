package com.animaldetector.learning

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class MqttPacketsTest {
    private fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }

    @Test fun remainingLengthEncoding() {
        assertArrayEquals(byteArrayOf(0), MqttPackets.encodeRemainingLength(0))
        assertArrayEquals(byteArrayOf(127), MqttPackets.encodeRemainingLength(127))
        assertArrayEquals(byteArrayOf(0x80.toByte(), 1), MqttPackets.encodeRemainingLength(128))
        assertArrayEquals(byteArrayOf(0xFF.toByte(), 0x7F), MqttPackets.encodeRemainingLength(16383))
        assertArrayEquals(byteArrayOf(0x80.toByte(), 0x80.toByte(), 1), MqttPackets.encodeRemainingLength(16384))
        // round trip
        for (v in listOf(0, 1, 127, 128, 321, 16383, 16384, 2097151, 268435455)) {
            val enc = MqttPackets.encodeRemainingLength(v)
            val (decoded, used) = MqttPackets.decodeRemainingLength(enc)
            assertEquals(v, decoded)
            assertEquals(enc.size, used)
        }
    }

    @Test fun connectPacketShape() {
        val p = MqttPackets.buildConnect("cid", username = "u", password = "p", keepAliveSeconds = 60)
        // fixed header: CONNECT (0x10); variable header starts "MQTT", level 4
        assertEquals(0x10, p[0].toInt())
        val bodyStart = 1 + MqttPackets.decodeRemainingLength(p, 1).second
        assertEquals(0, p[bodyStart].toInt()); assertEquals(4, p[bodyStart + 1].toInt())
        assertEquals('M'.code, p[bodyStart + 2].toInt())
        assertEquals(4, p[bodyStart + 6].toInt()) // protocol level
        // flags: clean session (0x02) + username (0x80) + password (0x40) = 0xC2
        assertEquals(0xC2, p[bodyStart + 7].toInt() and 0xFF)
        // keepalive 60 = 0x003C
        assertEquals(0, p[bodyStart + 8].toInt()); assertEquals(60, p[bodyStart + 9].toInt())
    }

    @Test fun connectWithoutCredentialsHasNoAuthFlags() {
        val p = MqttPackets.buildConnect("cid")
        val bodyStart = 1 + MqttPackets.decodeRemainingLength(p, 1).second
        assertEquals(0x02, p[bodyStart + 7].toInt() and 0xFF) // clean session only
    }

    @Test fun publishQos1PacketShape() {
        val payload = "hello".toByteArray()
        val p = MqttPackets.buildPublish("a/b", payload, packetId = 0x1234, qos = 1, retain = true)
        // PUBLISH QoS1 retained = 0x30 | 0x02 | 0x01 = 0x33
        assertEquals(0x33, p[0].toInt())
        val bodyStart = 1 + MqttPackets.decodeRemainingLength(p, 1).second
        // topic "a/b" length-prefixed
        assertEquals(0, p[bodyStart].toInt()); assertEquals(3, p[bodyStart + 1].toInt())
        assertEquals('a'.code, p[bodyStart + 2].toInt())
        // packet id right after topic
        assertEquals(0x12, p[bodyStart + 5].toInt()); assertEquals(0x34, p[bodyStart + 6].toInt())
        // payload at the end
        assertEquals("hello", String(p, p.size - 5, 5, Charsets.UTF_8))
        assertEquals(hex(payload), hex(p.copyOfRange(p.size - 5, p.size)))
    }

    @Test fun pingAndDisconnect() {
        assertArrayEquals(byteArrayOf(0xC0.toByte(), 0), MqttPackets.buildPingReq())
        assertArrayEquals(byteArrayOf(0xE0.toByte(), 0), MqttPackets.buildDisconnect())
    }

    @Test fun subscribePacketShape() {
        val p = MqttPackets.buildSubscribe("a/b", packetId = 0x1234, qos = 1)
        // SUBSCRIBE fixed header is 0x82 (type 8, reserved flags 0010)
        assertEquals(0x82, p[0].toInt() and 0xFF)
        val bodyStart = 1 + MqttPackets.decodeRemainingLength(p, 1).second
        // packet id first
        assertEquals(0x12, p[bodyStart].toInt()); assertEquals(0x34, p[bodyStart + 1].toInt())
        // topic length-prefixed, then the requested QoS byte
        assertEquals(0, p[bodyStart + 2].toInt()); assertEquals(3, p[bodyStart + 3].toInt())
        assertEquals('a'.code, p[bodyStart + 4].toInt())
        assertEquals(1, p[p.size - 1].toInt())
    }

    @Test fun subAckParsing() {
        assertEquals(0x1234, MqttPackets.subAckPacketId(byteArrayOf(0x12, 0x34, 0x01)))
        assertEquals(1, MqttPackets.subAckGranted(byteArrayOf(0x12, 0x34, 0x01)))
        assertEquals(0x80, MqttPackets.subAckGranted(byteArrayOf(0x12, 0x34, 0x80.toByte())))
        assertEquals(MqttPackets.SUBACK, MqttPackets.packetType(0x90))
    }

    @Test fun pubAckBuilderShape() {
        val p = MqttPackets.buildPubAck(0x1234)
        assertArrayEquals(byteArrayOf(0x40, 0x02, 0x12, 0x34), p)
    }

    @Test fun incomingPublishParseQos1() {
        // Build a server→client style PUBLISH (QoS 1) and parse it back.
        val wire = MqttPackets.buildPublish("x/y/ack", "filed".toByteArray(), packetId = 0x00AB, qos = 1)
        val first = wire[0].toInt()
        val (len, used) = MqttPackets.decodeRemainingLength(wire, 1)
        val body = wire.copyOfRange(1 + used, 1 + used + len)
        val msg = MqttPackets.parsePublish(first, body)
        assertEquals("x/y/ack", msg.topic)
        assertEquals(0x00AB, msg.packetId)
        assertEquals("filed", String(msg.payload, Charsets.UTF_8))
    }

    @Test fun incomingPublishParseQos0() {
        val wire = MqttPackets.buildPublish("t", byteArrayOf(9, 8, 7), packetId = 0, qos = 0)
        val first = wire[0].toInt()
        val (len, used) = MqttPackets.decodeRemainingLength(wire, 1)
        val body = wire.copyOfRange(1 + used, 1 + used + len)
        val msg = MqttPackets.parsePublish(first, body)
        assertEquals("t", msg.topic)
        assertEquals(null, msg.packetId)
        assertArrayEquals(byteArrayOf(9, 8, 7), msg.payload)
    }

    @Test fun pubAckParsing() {
        assertEquals(0x1234, MqttPackets.pubAckPacketId(byteArrayOf(0x12, 0x34)))
        assertEquals(MqttPackets.PUBACK, MqttPackets.packetType(0x40))
        assertEquals(MqttPackets.CONNACK, MqttPackets.packetType(0x20))
        assertEquals(0, MqttPackets.connAckReturnCode(byteArrayOf(0, 0)))
        assertEquals(5, MqttPackets.connAckReturnCode(byteArrayOf(0, 5)))
    }
}
