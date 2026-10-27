package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

/** teach/v1 contract shapes (SPEC §4): topics, meta/queue/ack
 *  parsing, the closed answer field set. */
class TeachContractTest {

    private val node = "camera_terrarium"
    private val id = "uncertain_20261027-081500_0.31"
    private val nonceB64 = Base64.getUrlEncoder().withoutPadding()
        .encodeToString(ByteArray(16) { it.toByte() })
    private val tagB64 = Base64.getUrlEncoder().withoutPadding()
        .encodeToString(ByteArray(32) { (it * 3).toByte() })

    private fun metaJson(
        idField: String = id,
        type: String = "teach_question",
        version: Int = 1,
        alg: String = "hmac-sha256-ctr+etm/v1",
        captured: String = "\"2026-10-27T08:15:00\"",
        confidence: String = "0.31",
        extra: String = ""
    ) = "{\"type\":\"$type\",\"version\":$version,\"question_id\":\"$idField\"," +
        "\"captured_at\":$captured,\"confidence\":$confidence," +
        "\"enc\":{\"alg\":\"$alg\",\"nonce\":\"$nonceB64\",\"tag\":\"$tagB64\"}," +
        "\"view\":{\"width\":960,\"height\":540,\"bytes\":81234}," +
        "\"frame\":{\"width\":1280,\"height\":720}$extra}"

    @Test fun topicBuildersCarryNodeAndId() {
        assertEquals("animal_detector/$node/teach/v1/question/$id",
            TeachContract.questionTopic(node, id))
        assertEquals("animal_detector/$node/teach/v1/meta/$id",
            TeachContract.metaTopic(node, id))
        assertEquals("animal_detector/$node/teach/v1/queue",
            TeachContract.queueTopic(node))
        assertEquals("animal_detector/$node/teach/v1/answer/$id",
            TeachContract.answerTopic(node, id))
        assertEquals("animal_detector/$node/teach/v1/ack/$id",
            TeachContract.ackTopic(node, id))
        assertEquals(
            listOf(
                "animal_detector/$node/teach/v1/question/+",
                "animal_detector/$node/teach/v1/meta/+",
                "animal_detector/$node/teach/v1/queue",
                "animal_detector/$node/teach/v1/ack/+"),
            TeachContract.downlinkFilters(node))
    }

    @Test fun routeParsing() {
        assertEquals(TeachContract.Route.QUESTION to id,
            TeachContract.route(node, TeachContract.questionTopic(node, id)))
        assertEquals(TeachContract.Route.META to id,
            TeachContract.route(node, TeachContract.metaTopic(node, id)))
        assertEquals(TeachContract.Route.QUEUE to null,
            TeachContract.route(node, TeachContract.queueTopic(node)))
        assertEquals(TeachContract.Route.ACK to id,
            TeachContract.route(node, TeachContract.ackTopic(node, id)))
        assertEquals(TeachContract.Route.UNKNOWN to null,
            TeachContract.route(node, "animal_detector/$node/learning/v2/ack/x"))
        assertEquals(TeachContract.Route.UNKNOWN to null,
            TeachContract.route("other_node", TeachContract.questionTopic(node, id)))
    }

    @Test fun subscribePacketCarriesTeachFilter() {
        // The existing packet builder carries the new filters unchanged.
        val p = MqttPackets.buildSubscribe(TeachContract.questionFilter(node), packetId = 7, qos = 1)
        val wire = String(p, Charsets.UTF_8)
        assertTrue(wire.contains("animal_detector/$node/teach/v1/question/+"))
    }

    @Test fun questionIdValidation() {
        assertTrue(TeachContract.isValidQuestionId(id))
        assertTrue(TeachContract.isValidQuestionId("uncertain_20261027-081500_0.31_2"))
        assertFalse(TeachContract.isValidQuestionId("a/b"))
        assertFalse(TeachContract.isValidQuestionId("a+b"))
        assertFalse(TeachContract.isValidQuestionId("a#b"))
        assertFalse(TeachContract.isValidQuestionId("a b"))
        assertFalse(TeachContract.isValidQuestionId(""))
        assertFalse(TeachContract.isValidQuestionId(".."))
        assertFalse(TeachContract.isValidQuestionId("."))
    }

    @Test fun metaParseFull() {
        val meta = TeachContract.parseMeta(metaJson(), id)
        assertTrue(meta != null)
        assertEquals(id, meta!!.questionId)
        assertEquals("2026-10-27T08:15:00", meta.capturedAt)
        assertEquals(0.31, meta.confidence!!, 0.0001)
        assertEquals(16, meta.nonce.size)
        assertEquals(32, meta.tag.size)
        assertEquals(960, meta.viewWidth)
        assertEquals(540, meta.viewHeight)
        assertEquals(81234L, meta.viewBytes)
        assertEquals(1280, meta.frameWidth)
        assertEquals(720, meta.frameHeight)
    }

    @Test fun metaParseNullablesStayNull() {
        // captured_at / confidence may be null — never invented (SPEC §4.2).
        val meta = TeachContract.parseMeta(
            metaJson(captured = "null", confidence = "null"), id)
        assertTrue(meta != null)
        assertNull(meta!!.capturedAt)
        assertNull(meta.confidence)
    }

    @Test fun metaParseIgnoresUnknownFields() {
        // Stated phone-side choice: unknown fields are ignored, so a
        // future add-on field can't blank the inbox.
        val meta = TeachContract.parseMeta(metaJson(extra = ",\"future_field\":true"), id)
        assertTrue(meta != null)
    }

    @Test fun metaParseRejects() {
        assertNull(TeachContract.parseMeta(metaJson(type = "phone_lesson"), id))
        assertNull(TeachContract.parseMeta(metaJson(version = 2), id))
        assertNull(TeachContract.parseMeta(metaJson(), "uncertain_someone_else"))
        assertNull(TeachContract.parseMeta(metaJson(idField = "uncertain_someone_else"), id))
        assertNull(TeachContract.parseMeta(metaJson(alg = "aes-gcm"), id))
        assertNull(TeachContract.parseMeta("not json", id))
        assertNull(TeachContract.parseMeta("{}", id))
    }

    @Test fun metaParseRejectsBadEncSizes() {
        val shortNonce = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(8))
        val json = metaJson().replace(nonceB64, shortNonce)
        assertNull(TeachContract.parseMeta(json, id))
        val shortTag = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(16))
        val json2 = metaJson().replace(tagB64, shortTag)
        assertNull(TeachContract.parseMeta(json2, id))
    }

    @Test fun queueParse() {
        val q = TeachContract.parseQueue(
            "{\"type\":\"teach_queue\",\"version\":1,\"awaiting\":37,\"pushed\":20,\"ts\":\"2026-10-27T12:00:00\"}")
        assertEquals(TeachContract.TeachQueue(37, 20), q)
        assertEquals(TeachContract.TeachQueue(0, 0), TeachContract.parseQueue(
            "{\"type\":\"teach_queue\",\"version\":1,\"awaiting\":0,\"pushed\":0}"))
        assertNull(TeachContract.parseQueue("{\"type\":\"teach_queue\",\"version\":2,\"awaiting\":1,\"pushed\":1}"))
        assertNull(TeachContract.parseQueue("{\"awaiting\":1}"))
    }

    @Test fun answerJsonYesAndNoHaveNoBox() {
        val yes = TeachContract.answerJson("tok", id, "yes", null, "2026-10-27T12:00:00Z")
        assertTrue(yes.contains("\"type\":\"teach_answer\""))
        assertTrue(yes.contains("\"version\":1"))
        assertTrue(yes.contains("\"question_id\":\"$id\""))
        assertTrue(yes.contains("\"pairing_token\":\"tok\""))
        assertTrue(yes.contains("\"answered_at\":\"2026-10-27T12:00:00Z\""))
        assertTrue(yes.contains("\"verdict\":\"yes\""))
        assertFalse(yes.contains("\"box\""))
        assertFalse(yes.contains("boxes"))
        val no = TeachContract.answerJson("tok", id, "no", null, "2026-10-27T12:00:00Z")
        assertTrue(no.contains("\"verdict\":\"no\""))
        assertFalse(no.contains("\"box\""))
    }

    @Test fun answerJsonBoxedSerialisesLikeV2() {
        val box = YoloBox(0.61f, 0.30f, 0.23f, 0.47f)
        val json = TeachContract.answerJson("tok", id, "boxed", box, "2026-10-27T12:00:00Z")
        // Same number style as ContractV2.metaJson's box (jsonFloat).
        assertTrue(json.contains("\"box\":{\"x\":0.61,\"y\":0.3,\"w\":0.23,\"h\":0.47}"))
        assertFalse(json.contains("boxes"))
    }

    @Test fun answerJsonRejectsBadShapes() {
        val box = YoloBox(0.1f, 0.1f, 0.2f, 0.2f)
        assertThrows { TeachContract.answerJson("tok", id, "boxed", null, "t") }
        assertThrows { TeachContract.answerJson("tok", id, "yes", box, "t") }
        assertThrows { TeachContract.answerJson("tok", id, "maybe", null, "t") }
        assertThrows { TeachContract.answerJson("tok", "bad/id", "yes", null, "t") }
        assertThrows { TeachContract.answerJson("tok", id, "boxed", YoloBox(0.9f, 0.9f, 0.5f, 0.5f), "t") }
    }

    private fun assertThrows(block: () -> Unit) {
        try {
            block()
        } catch (e: IllegalArgumentException) {
            return
        }
        throw AssertionError("expected IllegalArgumentException")
    }

    @Test fun ackParseAllStatuses() {
        val filed = TeachContract.parseAck("{\"question_id\":\"$id\",\"status\":\"filed\",\"filed\":true}")
        assertEquals("filed", filed.status); assertEquals(true, filed.filed); assertEquals(id, filed.questionId)
        val already = TeachContract.parseAck("{\"question_id\":\"$id\",\"status\":\"already_answered\",\"filed\":true}")
        assertEquals("already_answered", already.status); assertEquals(true, already.filed)
        val gone = TeachContract.parseAck("{\"question_id\":\"$id\",\"status\":\"gone\",\"filed\":false}")
        assertEquals("gone", gone.status); assertEquals(false, gone.filed)
        val err = TeachContract.parseAck(
            "{\"question_id\":\"$id\",\"status\":\"error\",\"filed\":false,\"reason\":\"pairing token not recognised\"}")
        assertEquals("error", err.status); assertEquals("pairing token not recognised", err.reason)
    }

    @Test fun base64TolerantDecode() {
        val bytes = ByteArray(16) { (it * 11 + 5).toByte() }
        val pinned = Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)
        assertTrue(bytes.contentEquals(TeachContract.decodeBase64Tolerant(pinned)))
        val paddedUrl = Base64.getUrlEncoder().encodeToString(bytes)
        assertTrue(bytes.contentEquals(TeachContract.decodeBase64Tolerant(paddedUrl)))
        val standard = Base64.getEncoder().encodeToString(bytes)
        assertTrue(bytes.contentEquals(TeachContract.decodeBase64Tolerant(standard)))
        assertNull(TeachContract.decodeBase64Tolerant(""))
        assertNull(TeachContract.decodeBase64Tolerant("!!!not-base64!!!"))
    }
}
