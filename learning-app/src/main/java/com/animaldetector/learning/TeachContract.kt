package com.animaldetector.learning

import java.util.Base64
import java.util.UUID

/**
 * MQTT contract teach/v1 (SPEC.md §4) — the panel Teach queue,
 * answerable from this app. A namespace beside the untouched
 * learning/v2: the add-on publishes retained SEALED question
 * pictures + meta (meta arrival is the commit point), a retained
 * queue-totals message, and truthful filing acks; the phone
 * publishes one small JSON answer per question. Pure Kotlin,
 * JVM-testable, mirroring ContractV2's shape.
 */
object TeachContract {

    fun questionTopic(node: String, questionId: String) =
        "animal_detector/$node/teach/v1/question/$questionId"

    fun metaTopic(node: String, questionId: String) =
        "animal_detector/$node/teach/v1/meta/$questionId"

    fun queueTopic(node: String) = "animal_detector/$node/teach/v1/queue"

    fun answerTopic(node: String, questionId: String) =
        "animal_detector/$node/teach/v1/answer/$questionId"

    fun ackTopic(node: String, questionId: String) =
        "animal_detector/$node/teach/v1/ack/$questionId"

    // -- Teach on demand (SPEC §14): the phone asks the add-on for
    // the camera's current picture; the add-on answers with exactly
    // one request status per request_id.

    fun requestTopic(node: String, requestId: String) =
        "animal_detector/$node/teach/v1/request/$requestId"

    fun requestStatusTopic(node: String, requestId: String) =
        "animal_detector/$node/teach/v1/request_status/$requestId"

    fun questionFilter(node: String) = "animal_detector/$node/teach/v1/question/+"
    fun metaFilter(node: String) = "animal_detector/$node/teach/v1/meta/+"
    fun ackFilter(node: String) = "animal_detector/$node/teach/v1/ack/+"
    fun requestStatusFilter(node: String) = "animal_detector/$node/teach/v1/request_status/+"

    /** The downlink subscriptions of SPEC §4.1, in subscribe order. */
    fun downlinkFilters(node: String): List<String> =
        listOf(questionFilter(node), metaFilter(node), queueTopic(node), ackFilter(node))

    /** What a teach session subscribes to: the §4.1 downlink set
     *  PLUS the §14 request-status family, so any session can hear
     *  the recorded outcome of an outstanding picture request. */
    fun sessionFilters(node: String): List<String> =
        downlinkFilters(node) + requestStatusFilter(node)

    /** Which downlink family a topic belongs to, + the id it carries
     *  (a question id, or a request id for REQUEST_STATUS). */
    enum class Route { QUESTION, META, QUEUE, ACK, REQUEST_STATUS, UNKNOWN }

    fun route(node: String, topic: String): Pair<Route, String?> {
        val prefix = "animal_detector/$node/teach/v1/"
        if (!topic.startsWith(prefix)) return Route.UNKNOWN to null
        val rest = topic.substring(prefix.length)
        return when {
            rest == "queue" -> Route.QUEUE to null
            rest.startsWith("question/") -> Route.QUESTION to rest.substring("question/".length)
            rest.startsWith("meta/") -> Route.META to rest.substring("meta/".length)
            rest.startsWith("ack/") -> Route.ACK to rest.substring("ack/".length)
            rest.startsWith("request_status/") ->
                Route.REQUEST_STATUS to rest.substring("request_status/".length)
            else -> Route.UNKNOWN to null
        }
    }

    private val QUESTION_ID_RE = Regex("^[A-Za-z0-9._\\-]+$")

    /** SPEC §5: letters, digits, `_`, `-`, `.` only — also filename-safe. */
    fun isValidQuestionId(id: String): Boolean =
        id.length in 1..200 && id != "." && id != ".." && QUESTION_ID_RE.matches(id)

    // -- Picture requests (uplink, SPEC §14.2) --------------------------

    private val REQUEST_ID_RE = Regex("^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")

    /** SPEC §14.2: the request_id has the v2 event-id shape — the
     *  same shape the ids this app mints for lessons already have. */
    fun isValidRequestId(id: String): Boolean = REQUEST_ID_RE.matches(id)

    /** A fresh request id (a UUID string matches the pinned shape). */
    fun newRequestId(): String = UUID.randomUUID().toString()

    /**
     * The one request message. Field set exactly per SPEC §14.2 —
     * closed, like the answer's: the add-on rejects unknown fields.
     * The request_id in the payload MUST equal the id in the topic;
     * requested_at is informational (the phone's clock).
     */
    fun requestJson(pairingToken: String, requestId: String, requestedAt: String): String {
        require(isValidRequestId(requestId)) { "bad request id" }
        return buildString {
            append("{")
            append("\"type\":\"teach_request\",")
            append("\"version\":1,")
            append("\"request_id\":${jsonStr(requestId)},")
            append("\"pairing_token\":${jsonStr(pairingToken)},")
            append("\"requested_at\":${jsonStr(requestedAt)}")
            append("}")
        }
    }

    // -- Request status (downlink, SPEC §14.6) --------------------------

    const val STATUS_SENT = "sent"
    const val STATUS_NO_PICTURE = "no_picture"
    const val STATUS_RATE_LIMITED = "rate_limited"
    const val STATUS_ERROR = "error"
    val REQUEST_STATUSES =
        listOf(STATUS_SENT, STATUS_NO_PICTURE, STATUS_RATE_LIMITED, STATUS_ERROR)

    data class TeachRequestStatus(
        val requestId: String?,
        val status: String?,       // sent | no_picture | rate_limited | error (closed set)
        val questionId: String?,   // present on "sent": the item that follows
        val reason: String?        // present on the other three, plain words
    )

    /**
     * Parse a request status. The status set is CLOSED (SPEC §14.6);
     * an unknown status word is preserved here and IGNORED by the
     * outcome mapping (TeachLogic.outcomeForRequestStatus) — a
     * future status this app doesn't understand must not resolve or
     * kill a wait it doesn't describe; the 90 s request deadline
     * remains the backstop.
     */
    fun parseRequestStatus(json: String): TeachRequestStatus = TeachRequestStatus(
        requestId = JsonRead.strField(json, "request_id"),
        status = JsonRead.strField(json, "status"),
        questionId = JsonRead.strField(json, "question_id"),
        reason = JsonRead.strField(json, "reason")
    )

    /**
     * Base64 decode tolerant of alphabet + padding variation. The
     * PINNED wire form (SPEC §10.3 pin 4) is RFC 4648 §5 URL-safe, NO
     * padding — that form is accepted, and so are the standard
     * alphabet and padded spellings of the same bytes. Null on
     * anything undecodable or empty.
     */
    fun decodeBase64Tolerant(s: String): ByteArray? {
        val cleaned = s.trim().replace(Regex("\\s"), "")
            .replace('-', '+').replace('_', '/')
        if (cleaned.isEmpty()) return null
        val padded = cleaned + "=".repeat((4 - cleaned.length % 4) % 4)
        return try {
            Base64.getDecoder().decode(padded).takeIf { it.isNotEmpty() }
        } catch (e: Exception) {
            null
        }
    }

    // -- Question meta (downlink, SPEC §4.2) ----------------------------

    data class TeachMeta(
        val questionId: String,
        val capturedAt: String?,          // may be null — never invented
        val confidence: Double?,          // may be null
        val nonce: ByteArray,             // 16 bytes, from enc
        val tag: ByteArray,               // 32 bytes, from enc
        val viewWidth: Int?,
        val viewHeight: Int?,
        val viewBytes: Long?,
        val frameWidth: Int?,
        val frameHeight: Int?,
        // SPEC §14.4: true only on items the owner asked for via
        // teach on demand; ordinary questions omit the field.
        val requested: Boolean = false
    )

    private fun numField(json: String, key: String): Double? =
        Regex("\"$key\"\\s*:\\s*(-?[0-9]+(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)")
            .find(json)?.groupValues?.get(1)?.toDoubleOrNull()

    /** The `{...}` substring of the object value at [key], brace-matched. */
    private fun objectField(json: String, key: String): String? {
        val keyIdx = json.indexOf("\"$key\"")
        if (keyIdx < 0) return null
        val open = json.indexOf('{', keyIdx)
        if (open < 0) return null
        var depth = 0
        for (i in open until json.length) {
            when (json[i]) {
                '{' -> depth++
                '}' -> {
                    depth--
                    if (depth == 0) return json.substring(open, i + 1)
                }
            }
        }
        return null
    }

    /**
     * Parse a question meta. Phone-side reading choice: UNKNOWN
     * fields are IGNORED (a future add-on may add fields; rejecting
     * them would blank the inbox), while the known required fields
     * are strict — type/version must match, the id must equal the
     * topic's id, `enc.alg` must be the one construction this app
     * can open, and nonce/tag must decode to their pinned sizes.
     * Anything else ⇒ null (the question is not displayable).
     */
    fun parseMeta(json: String, expectedQuestionId: String): TeachMeta? {
        if (JsonRead.strField(json, "type") != "teach_question") return null
        if (JsonRead.intField(json, "version") != 1L) return null
        val id = JsonRead.strField(json, "question_id") ?: return null
        if (id != expectedQuestionId || !isValidQuestionId(id)) return null
        val enc = objectField(json, "enc") ?: return null
        if (JsonRead.strField(enc, "alg") != SealedImage.ALG) return null
        val nonce = JsonRead.strField(enc, "nonce")?.let { decodeBase64Tolerant(it) } ?: return null
        val tag = JsonRead.strField(enc, "tag")?.let { decodeBase64Tolerant(it) } ?: return null
        if (nonce.size != SealedImage.NONCE_BYTES || tag.size != SealedImage.TAG_BYTES) return null
        // SPEC §14.4's one optional field: "requested" is present
        // ONLY on requested items and is a JSON boolean there.
        // Absent ⇒ ordinary question (false). Present but not a
        // boolean ⇒ the meta is malformed — same strictness as the
        // other known fields: the question is not displayable.
        val requested = if (Regex("\"requested\"\\s*:").containsMatchIn(json)) {
            JsonRead.boolField(json, "requested") ?: return null
        } else false
        val view = objectField(json, "view")
        val frame = objectField(json, "frame")
        return TeachMeta(
            questionId = id,
            capturedAt = JsonRead.strField(json, "captured_at"),
            confidence = numField(json, "confidence"),
            nonce = nonce,
            tag = tag,
            viewWidth = view?.let { JsonRead.intField(it, "width")?.toInt() },
            viewHeight = view?.let { JsonRead.intField(it, "height")?.toInt() },
            viewBytes = view?.let { JsonRead.intField(it, "bytes") },
            frameWidth = frame?.let { JsonRead.intField(it, "width")?.toInt() },
            frameHeight = frame?.let { JsonRead.intField(it, "height")?.toInt() },
            requested = requested
        )
    }

    // -- Queue state (downlink, SPEC §4.3) -------------------------------

    data class TeachQueue(
        val awaiting: Int,
        val pushed: Int,
        // v0.4.7: OPTIONAL model news, read tolerantly (the same
        // phone-side reading choice as question meta: unknown or
        // absent fields never blank the totals). No add-on sends
        // these yet — when one does, the phone can finally say
        // which model is running and everything it can recognise
        // (ProgressLogic.lookingForText). Absent ⇒ null/empty, and
        // the screen says the detector didn't tell the phone.
        val modelName: String? = null,
        val classes: List<String> = emptyList()
    )

    /** The string elements of a JSON array field, tolerantly: the
     *  array's `[...]` span is bracket-matched, then every quoted
     *  string inside it is taken in order. Absent or unparseable
     *  ⇒ empty (never an error — see the reading choice above). */
    private fun strArrayField(json: String, key: String): List<String> {
        val keyIdx = json.indexOf("\"$key\"")
        if (keyIdx < 0) return emptyList()
        val colon = json.indexOf(':', keyIdx)
        if (colon < 0) return emptyList()
        // The value itself must be the array — a `[` belonging to
        // some LATER field is not this field's value.
        val open = colon + 1 + json.substring(colon + 1).indexOfFirst { !it.isWhitespace() }
        if (open >= json.length || json[open] != '[') return emptyList()
        var depth = 0
        var close = -1
        for (i in open until json.length) {
            when (json[i]) {
                '[' -> depth++
                ']' -> {
                    depth--
                    if (depth == 0) { close = i; break }
                }
            }
        }
        if (close < 0) return emptyList()
        val inner = json.substring(open + 1, close)
        return Regex("\"((?:[^\"\\\\]|\\\\.)*)\"").findAll(inner)
            .map { it.groupValues[1] }
            .filter { it.isNotBlank() }
            .toList()
    }

    fun parseQueue(json: String): TeachQueue? {
        if (JsonRead.strField(json, "type") != "teach_queue") return null
        if (JsonRead.intField(json, "version") != 1L) return null
        val awaiting = JsonRead.intField(json, "awaiting") ?: return null
        val pushed = JsonRead.intField(json, "pushed") ?: return null
        if (awaiting < 0 || pushed < 0) return null
        return TeachQueue(
            awaiting.toInt(), pushed.toInt(),
            modelName = JsonRead.strField(json, "model")?.takeIf { it.isNotBlank() },
            classes = strArrayField(json, "classes").distinct()
        )
    }

    // -- Answer (uplink, SPEC §4.4) ---------------------------------------

    const val VERDICT_YES = "yes"
    const val VERDICT_NO = "no"
    const val VERDICT_BOXED = "boxed"
    val VERDICTS = listOf(VERDICT_YES, VERDICT_NO, VERDICT_BOXED)

    /**
     * The one answer message. Field set exactly per SPEC §4.4:
     * `box` present ONLY for verdict "boxed"; a `boxes` field is
     * NEVER emitted (multi-box lessons are panel-only in v1, and
     * the add-on rejects the field loudly). answered_at is fixed
     * when the user composes the answer and does not change across
     * retries — a retry is the same answer (SPEC §8 idempotence).
     */
    fun answerJson(
        pairingToken: String,
        questionId: String,
        verdict: String,
        box: YoloBox?,
        answeredAt: String
    ): String {
        require(verdict in VERDICTS) { "unknown verdict: $verdict" }
        require(isValidQuestionId(questionId)) { "bad question id" }
        if (verdict == VERDICT_BOXED) {
            require(box != null && box.isValid()) { "a boxed answer needs a valid box" }
        } else {
            require(box == null) { "box is only for a boxed answer" }
        }
        return buildString {
            append("{")
            append("\"type\":\"teach_answer\",")
            append("\"version\":1,")
            append("\"question_id\":${jsonStr(questionId)},")
            append("\"pairing_token\":${jsonStr(pairingToken)},")
            append("\"answered_at\":${jsonStr(answeredAt)},")
            append("\"verdict\":${jsonStr(verdict)}")
            if (box != null) {
                append(",\"box\":{\"x\":${jsonFloat(box.x)},\"y\":${jsonFloat(box.y)}," +
                    "\"w\":${jsonFloat(box.w)},\"h\":${jsonFloat(box.h)}}")
            }
            append("}")
        }
    }

    // -- Answer ack (downlink, SPEC §4.6) ---------------------------------

    data class TeachAck(
        val questionId: String?,
        val status: String?,   // filed | already_answered | gone | error
        val filed: Boolean?,
        val reason: String?
    )

    fun parseAck(json: String): TeachAck = TeachAck(
        questionId = JsonRead.strField(json, "question_id"),
        status = JsonRead.strField(json, "status"),
        filed = JsonRead.boolField(json, "filed"),
        reason = JsonRead.strField(json, "reason")
    )
}
