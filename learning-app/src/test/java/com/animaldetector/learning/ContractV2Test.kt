package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Contract v2 (DESIGN.md §1): topics, meta JSON shape, ack parsing. */
class ContractV2Test {
    private fun lesson() = Example(
        id = "123e4567-e89b-12d3-a456-426614174000",
        capturedAt = "2026-10-27T06:00:00Z",
        confirmedLabel = Labels.BEARDED_DRAGON,
        box = YoloBox(0.1f, 0.2f, 0.3f, 0.4f),
        cameraId = ContractV2.CAMERA_ID,
        verification = Labels.CONFIRMED
    )

    @Test fun topicBuilders() {
        assertEquals(
            "animal_detector/direct_rtsp/learning/v2/frame/abc",
            ContractV2.frameTopic("direct_rtsp", "abc"))
        assertEquals(
            "animal_detector/direct_rtsp/learning/v2/meta/abc",
            ContractV2.metaTopic("direct_rtsp", "abc"))
        assertEquals(
            "animal_detector/direct_rtsp/learning/v2/ack/abc",
            ContractV2.ackTopic("direct_rtsp", "abc"))
    }

    @Test fun metaJsonShape() {
        val json = ContractV2.metaJson("tok123", lesson())
        assertTrue(json.contains("\"event_id\":\"123e4567-e89b-12d3-a456-426614174000\""))
        assertTrue(json.contains("\"type\":\"phone_lesson\""))
        assertTrue(json.contains("\"version\":2"))
        assertTrue(json.contains("\"pairing_token\":\"tok123\""))
        assertTrue(json.contains("\"captured_at\":\"2026-10-27T06:00:00Z\""))
        // Box rides in the phone's top-left + size form (the add-on
        // converts to corners when filing — its own test pins that).
        assertTrue(json.contains("\"box\":{\"x\":0.1,\"y\":0.2,\"w\":0.3,\"h\":0.4}"))
        assertTrue(json.contains("\"camera_id\":\"phone_camera\""))
        assertTrue(json.contains("\"source\":\"out_of_cage\""))
    }

    @Test fun legacyRowsGetLegacySource() {
        val legacy = lesson().copy(cameraId = "camera.terrarium")
        assertEquals("legacy", ContractV2.sourceFor(legacy))
        assertTrue(ContractV2.metaJson("t", legacy).contains("\"source\":\"legacy\""))
    }

    @Test(expected = IllegalArgumentException::class)
    fun metaWithoutBoxRejected() {
        ContractV2.metaJson("t", lesson().copy(box = null))
    }

    @Test fun testMetaShape() {
        val json = ContractV2.testMetaJson("tok", "test-1", "2026-10-27T06:00:00Z")
        assertTrue(json.contains("\"box\":null"))
        assertTrue(json.contains("\"test\":true"))
        assertTrue(json.contains("\"pairing_token\":\"tok\""))
    }

    @Test fun ackParsing() {
        val filed = ContractV2.parseAck("{\"status\":\"filed\"}")
        assertEquals("filed", filed.status)
        val dup = ContractV2.parseAck("{\"status\":\"duplicate\"}")
        assertEquals("duplicate", dup.status)
        val err = ContractV2.parseAck("{\"status\":\"error\",\"reason\":\"bad token\"}")
        assertEquals("error", err.status)
        assertEquals("bad token", err.reason)
        val test = ContractV2.parseAck("{\"filed\":false,\"test\":\"ok\"}")
        assertFalse(test.filed!!)
        assertTrue(test.testOk)
        assertNull(test.status)
    }
}
