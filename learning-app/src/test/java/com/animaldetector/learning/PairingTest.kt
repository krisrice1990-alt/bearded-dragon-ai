package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pairing payload parse/reject (DESIGN.md §2, §5 phone tests). */
class PairingTest {
    private val payloadJson =
        "{\"v\":2,\"kind\":\"dragon_learning_pairing\"," +
            "\"ha_label\":\"Home Assistant · Bearded Dragon Detector\"," +
            "\"mqtt\":{\"host\":\"192.168.1.10\",\"port\":1883,\"tls\":false," +
            "\"username\":\"mqtt_user\",\"password\":\"mqtt_pass\"}," +
            "\"node\":\"direct_rtsp\",\"pairing_token\":\"aabbccdd\"," +
            "\"pet_name\":\"Biscuit\"}"

    @Test fun parsesPanelPayload() {
        val p = Pairing.parseJson(payloadJson)!!
        assertEquals("Home Assistant · Bearded Dragon Detector", p.haLabel)
        assertEquals("192.168.1.10", p.mqttHost)
        assertEquals(1883, p.mqttPort)
        assertFalse(p.mqttTls)
        assertEquals("mqtt_user", p.mqttUsername)
        assertEquals("mqtt_pass", p.mqttPassword)
        assertEquals("direct_rtsp", p.node)
        assertEquals("aabbccdd", p.pairingToken)
        assertEquals("Biscuit", p.petName)
        assertEquals("Biscuit", p.petDisplay())
    }

    @Test fun tlsAndBlankPetName() {
        val p = Pairing.parseJson(
            payloadJson.replace("\"tls\":false", "\"tls\":true")
                .replace("\"pet_name\":\"Biscuit\"", "\"pet_name\":\"\""))!!
        assertTrue(p.mqttTls)
        assertEquals("your pet", p.petDisplay())
    }

    @Test fun deepLinkRoundTrip() {
        val link = Pairing.linkForJson(payloadJson)
        assertTrue(link.startsWith("dragonlearning://pair?d="))
        val p = Pairing.fromLink(link)!!
        assertEquals("direct_rtsp", p.node)
        assertEquals("aabbccdd", p.pairingToken)
    }

    @Test fun bareBodyAndRawJsonAccepted() {
        val link = Pairing.linkForJson(payloadJson)
        val body = link.substringAfter("?d=")
        assertEquals("direct_rtsp", Pairing.fromLink(body)!!.node)
        assertEquals("direct_rtsp", Pairing.fromLink(payloadJson)!!.node)
    }

    @Test fun rejectsBadVersionAndKind() {
        assertNull(Pairing.parseJson(payloadJson.replace("\"v\":2", "\"v\":1")))
        assertNull(Pairing.parseJson(payloadJson.replace("dragon_learning_pairing", "something_else")))
        assertNull(Pairing.fromLink("dragonlearning://pair?d=%%%not-base64%%%"))
    }

    @Test fun rejectsMissingPieces() {
        assertNull(Pairing.parseJson(payloadJson.replace("\"host\":\"192.168.1.10\",", "")))
        assertNull(Pairing.parseJson(
            payloadJson.replace("\"host\":\"192.168.1.10\"", "\"host\":\"\"")))
        assertNull(Pairing.parseJson(payloadJson.replace("\"pairing_token\":\"aabbccdd\",", "")))
        assertNull(Pairing.parseJson(payloadJson.replace("\"node\":\"direct_rtsp\",", "")))
        assertNull(Pairing.parseJson(payloadJson.replace("\"port\":1883", "\"port\":70000")))
        assertNull(Pairing.parseJson("{\"v\":2}"))
        assertNull(Pairing.fromLink(""))
        assertNull(Pairing.fromLink("hello world"))
    }

    @Test fun truncatedBase64Rejected() {
        val link = Pairing.linkForJson(payloadJson)
        // Dropping 60 chars cuts the decoded JSON inside the pairing
        // token value — an unparseable payload must be refused, not
        // silently paired with a partial token.
        assertNull(Pairing.fromLink(link.dropLast(60)))
    }
}
