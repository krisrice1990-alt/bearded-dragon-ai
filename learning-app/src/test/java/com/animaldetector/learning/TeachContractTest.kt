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

    @Test fun queueParseModelNews() {
        // The optional v0.4.7 fields, when an add-on sends them.
        val q = TeachContract.parseQueue(
            "{\"type\":\"teach_queue\",\"version\":1,\"awaiting\":3,\"pushed\":3," +
                "\"model\":\"spike-local-v2\"," +
                "\"classes\":[\"bearded_dragon\",\"heating_lamp\",\"rock\",\"stick\"]}")
        assertEquals("spike-local-v2", q?.modelName)
        assertEquals(
            listOf("bearded_dragon", "heating_lamp", "rock", "stick"), q?.classes)
        // Duplicates collapse; blanks drop; order is the sender's.
        val dup = TeachContract.parseQueue(
            "{\"type\":\"teach_queue\",\"version\":1,\"awaiting\":1,\"pushed\":1," +
                "\"classes\":[\"rock\",\"rock\",\"\",\"stick\"]}")
        assertEquals(listOf("rock", "stick"), dup?.classes)
        // Malformed model news never blanks the totals.
        val bad = TeachContract.parseQueue(
            "{\"type\":\"teach_queue\",\"version\":1,\"awaiting\":2,\"pushed\":2," +
                "\"model\":42,\"classes\":\"rock\"}")
        assertEquals(2, bad?.awaiting)
        assertNull(bad?.modelName)
        assertEquals(emptyList<String>(), bad?.classes)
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

    // -- Teach on demand (SPEC §14) --------------------------------------

    private val requestId = "3f6b2a90-1234-4abc-8def-0123456789ab"
    private val requestedItemId = "requested_20261027-210500"

    @Test fun requestTopicsAndFilters() {
        assertEquals("animal_detector/$node/teach/v1/request/$requestId",
            TeachContract.requestTopic(node, requestId))
        assertEquals("animal_detector/$node/teach/v1/request_status/$requestId",
            TeachContract.requestStatusTopic(node, requestId))
        assertEquals("animal_detector/$node/teach/v1/request_status/+",
            TeachContract.requestStatusFilter(node))
        // A session subscribes to the §4.1 set PLUS the status family.
        assertEquals(
            TeachContract.downlinkFilters(node) + TeachContract.requestStatusFilter(node),
            TeachContract.sessionFilters(node))
        assertEquals(5, TeachContract.sessionFilters(node).size)
    }

    @Test fun routeParsesRequestStatus() {
        assertEquals(TeachContract.Route.REQUEST_STATUS to requestId,
            TeachContract.route(node, TeachContract.requestStatusTopic(node, requestId)))
        // The uplink request topic itself is not a downlink route.
        assertEquals(TeachContract.Route.UNKNOWN to null,
            TeachContract.route(node, TeachContract.requestTopic(node, requestId)))
    }

    @Test fun requestIdValidation() {
        assertTrue(TeachContract.isValidRequestId(requestId))
        assertTrue(TeachContract.isValidRequestId(TeachContract.newRequestId()))
        assertTrue(TeachContract.isValidRequestId("a1234567"))   // 8 chars: the minimum
        assertTrue(TeachContract.isValidRequestId("a".repeat(64)))
        assertFalse(TeachContract.isValidRequestId("a123456"))    // 7: too short
        assertFalse(TeachContract.isValidRequestId("a".repeat(65)))
        assertFalse(TeachContract.isValidRequestId("_1234567"))   // must start alnum
        assertFalse(TeachContract.isValidRequestId("-1234567"))
        assertFalse(TeachContract.isValidRequestId("abc def12"))
        assertFalse(TeachContract.isValidRequestId("abc/def12"))
        assertFalse(TeachContract.isValidRequestId("abc.def12"))  // no dots in this shape
        assertFalse(TeachContract.isValidRequestId(""))
    }

    @Test fun requestJsonIsTheClosedSet() {
        val json = TeachContract.requestJson("tok", requestId, "2026-10-27T21:05:00Z")
        assertEquals(
            "{\"type\":\"teach_request\",\"version\":1," +
                "\"request_id\":\"$requestId\",\"pairing_token\":\"tok\"," +
                "\"requested_at\":\"2026-10-27T21:05:00Z\"}",
            json)
        // The payload id is the topic id by construction (one value).
        assertThrows { TeachContract.requestJson("tok", "bad/id", "t") }
        assertThrows { TeachContract.requestJson("tok", "short", "t") }
    }

    @Test fun requestStatusParsing() {
        val sent = TeachContract.parseRequestStatus(
            "{\"request_id\":\"$requestId\",\"status\":\"sent\",\"question_id\":\"$requestedItemId\"}")
        assertEquals(requestId, sent.requestId)
        assertEquals("sent", sent.status)
        assertEquals(requestedItemId, sent.questionId)
        assertNull(sent.reason)
        val noPic = TeachContract.parseRequestStatus(
            "{\"request_id\":\"$requestId\",\"status\":\"no_picture\"," +
                "\"reason\":\"No picture right now — the camera has not sent a new frame.\"}")
        assertEquals("no_picture", noPic.status)
        assertEquals("No picture right now — the camera has not sent a new frame.", noPic.reason)
        assertNull(noPic.questionId)
        val limited = TeachContract.parseRequestStatus(
            "{\"request_id\":\"$requestId\",\"status\":\"rate_limited\"," +
                "\"reason\":\"One picture at a time — give it a few seconds.\"}")
        assertEquals("rate_limited", limited.status)
        val err = TeachContract.parseRequestStatus(
            "{\"request_id\":\"$requestId\",\"status\":\"error\"," +
                "\"reason\":\"pairing token not recognised — connect again from Home Assistant\"}")
        assertEquals("error", err.status)
        assertTrue(err.reason!!.startsWith("pairing"))
        // An unknown status word is preserved by the parser; the
        // outcome mapping (TeachLogic) is what ignores it.
        val unknown = TeachContract.parseRequestStatus(
            "{\"request_id\":\"$requestId\",\"status\":\"mystery\"}")
        assertEquals("mystery", unknown.status)
        val empty = TeachContract.parseRequestStatus("{}")
        assertNull(empty.status); assertNull(empty.requestId)
    }

    @Test fun metaRequestedFlag() {
        // Present and true — only requested items carry it (§14.4).
        val req = TeachContract.parseMeta(metaJson(extra = ",\"requested\":true"), id)
        assertTrue(req != null)
        assertTrue(req!!.requested)
        // Explicit false parses as an ordinary question.
        val notReq = TeachContract.parseMeta(metaJson(extra = ",\"requested\":false"), id)
        assertTrue(notReq != null)
        assertFalse(notReq!!.requested)
        // Absent (every ordinary question) ⇒ false.
        val absent = TeachContract.parseMeta(metaJson(), id)
        assertTrue(absent != null)
        assertFalse(absent!!.requested)
    }

    @Test fun metaRequestedFlagMalformedIsRejected() {
        // Present but not a JSON boolean ⇒ malformed meta, the same
        // strictness as the other known fields: not displayable.
        assertNull(TeachContract.parseMeta(metaJson(extra = ",\"requested\":\"yes\""), id))
        assertNull(TeachContract.parseMeta(metaJson(extra = ",\"requested\":1"), id))
        assertNull(TeachContract.parseMeta(metaJson(extra = ",\"requested\":null"), id))
    }

    @Test fun boxedAnswerOnRequestedIdMatchesQuestionShape() {
        // Regression: a requested item is answered with the SAME
        // answer message as a question — identical field set and
        // shape, only the id differs (SPEC §14.1 step 4).
        val box = YoloBox(0.61f, 0.30f, 0.23f, 0.47f)
        val forQuestion = TeachContract.answerJson("tok", id, "boxed", box, "2026-10-27T21:06:00Z")
        val forRequested = TeachContract.answerJson(
            "tok", requestedItemId, "boxed", box, "2026-10-27T21:06:00Z")
        assertEquals(forQuestion.replace(id, "<ID>"), forRequested.replace(requestedItemId, "<ID>"))
        assertTrue(forRequested.contains("\"question_id\":\"$requestedItemId\""))
        assertFalse(forRequested.contains("boxes"))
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
