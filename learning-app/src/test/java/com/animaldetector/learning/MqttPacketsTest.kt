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

    @Test fun pubAckParsing() {
        assertEquals(0x1234, MqttPackets.pubAckPacketId(byteArrayOf(0x12, 0x34)))
        assertEquals(MqttPackets.PUBACK, MqttPackets.packetType(0x40))
        assertEquals(MqttPackets.CONNACK, MqttPackets.packetType(0x20))
        assertEquals(0, MqttPackets.connAckReturnCode(byteArrayOf(0, 0)))
        assertEquals(5, MqttPackets.connAckReturnCode(byteArrayOf(0, 5)))
    }
}
