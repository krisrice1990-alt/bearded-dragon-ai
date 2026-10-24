package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ContractJsonTest {
    private fun dragon() = Example(
        id = "123e4567-e89b-12d3-a456-426614174000",
        capturedAt = "2026-10-24T17:00:00Z",
        confirmedLabel = Labels.BEARDED_DRAGON,
        behaviourTag = "basking",
        box = YoloBox(0.1f, 0.2f, 0.3f, 0.4f),
        cameraId = "camera.terrarium",
        modelName = "bearded_dragon.onnx",
        modelVersion = "v1",
        aiPrediction = Labels.NO_DRAGON,
        aiConfidence = 0.42f,
        verification = Labels.CORRECTED,
        notes = "on the log"
    )

    @Test fun exampleJsonMatchesContract() {
        val json = ContractJson.exampleJson(dragon())
        assertTrue(json.contains("\"event_id\":\"123e4567-e89b-12d3-a456-426614174000\""))
        assertTrue(json.contains("\"type\":\"learning_example\""))
        assertTrue(json.contains("\"version\":1"))
        assertTrue(json.contains("\"captured_at\":\"2026-10-24T17:00:00Z\""))
        assertTrue(json.contains("\"confirmed_label\":\"bearded_dragon\""))
        assertTrue(json.contains("\"behaviour_tag\":\"basking\""))
        assertTrue(json.contains("\"box\":{\"x\":0.1,\"y\":0.2,\"w\":0.3,\"h\":0.4}"))
        assertTrue(json.contains("\"camera_id\":\"camera.terrarium\""))
        assertTrue(json.contains("\"ai_confidence\":0.42"))
        assertTrue(json.contains("\"verification\":\"corrected\""))
        assertTrue(json.contains("\"image_included\":false"))
    }

    @Test fun noDragonForcesNullBox() {
        val json = ContractJson.exampleJson(
            dragon().copy(confirmedLabel = Labels.NO_DRAGON, behaviourTag = null, box = YoloBox(0f, 0f, 1f, 1f))
        )
        assertTrue(json.contains("\"box\":null"))
        assertTrue(json.contains("\"behaviour_tag\":null"))
    }

    @Test fun notesAreEscaped() {
        val json = ContractJson.exampleJson(dragon().copy(notes = "say \"hi\"\nnow"))
        assertTrue(json.contains("say \\\"hi\\\"\\nnow"))
        assertFalse(json.contains("say \"hi\""))
    }

    @Test(expected = IllegalArgumentException::class)
    fun outOfRangeConfidenceRejected() {
        ContractJson.exampleJson(dragon().copy(aiConfidence = 1.5f))
    }

    @Test(expected = IllegalArgumentException::class)
    fun unknownBehaviourRejected() {
        ContractJson.exampleJson(dragon().copy(behaviourTag = "flying"))
    }

    @Test fun statusJsonMatchesContract() {
        val json = ContractJson.statusJson(12, 3, "2026-10-24T17:05:00Z", "0.1.0")
        assertEquals(
            "{\"type\":\"learning_status\",\"version\":1,\"app_device\":\"learning_app\"," +
                "\"total_examples\":12,\"pending_uploads\":3," +
                "\"last_sync_at\":\"2026-10-24T17:05:00Z\",\"app_version\":\"0.1.0\"}",
            json
        )
        assertTrue(ContractJson.statusJson(0, 0, null, "0.1.0").contains("\"last_sync_at\":null"))
    }

    @Test fun topicsUseNodeSlug() {
        assertEquals("animal_detector/camera_terrarium/learning/inbox", ContractJson.inboxTopic("camera.terrarium"))
        assertEquals("animal_detector/camera_terrarium/learning/status", ContractJson.statusTopic("camera.terrarium"))
    }
}
