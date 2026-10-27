package com.animaldetector.learning

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * One queued lesson. DB-backed fields first (the learning.db schema is
 * unchanged from v0.1.x — columns v2 no longer uses simply stop being
 * written), then phone-local send state.
 */
data class Example(
    val id: String,                                  // event_id (uuid4), dedupe key
    val capturedAt: String,                          // ISO-8601 UTC
    val confirmedLabel: String,                      // bearded_dragon | no_dragon
    val behaviourTag: String? = null,
    val box: YoloBox? = null,                        // null iff no_dragon
    val border: YoloBox? = null,                     // legacy only (v0.1.6); v2 never writes it
    val cameraId: String = "phone_camera",
    val modelName: String? = null,
    val modelVersion: String? = null,
    val aiPrediction: String? = null,
    val aiConfidence: Float? = null,
    val verification: String = Labels.CONFIRMED,     // confirmed|corrected|unconfirmed
    val notes: String = "",
    // local-only fields
    val imagePath: String = "",
    val exported: Boolean = false,
    val syncState: String = SYNC_PENDING,            // pending|sent|acked|failed
    val syncAttempts: Int = 0,
    val lastError: String? = null
) {
    companion object {
        const val SYNC_PENDING = "pending"
        const val SYNC_SENT = "sent"
        const val SYNC_ACKED = "acked"
        const val SYNC_FAILED = "failed"
    }
}

object IsoTime {
    fun nowIso(): String = format(System.currentTimeMillis())
    fun format(epochMillis: Long): String {
        val df = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
        df.timeZone = TimeZone.getTimeZone("UTC")
        return df.format(Date(epochMillis))
    }
}

/** Minimal JSON string escaping (pure Kotlin, testable). */
fun jsonEscape(s: String): String = buildString {
    for (c in s) when (c) {
        '"' -> append("\\\"")
        '\\' -> append("\\\\")
        '\n' -> append("\\n")
        '\r' -> append("\\r")
        '\t' -> append("\\t")
        else -> if (c < ' ') append(String.format(Locale.US, "\\u%04x", c.code)) else append(c)
    }
}

fun jsonStr(s: String?): String = if (s == null) "null" else "\"${jsonEscape(s)}\""

fun jsonFloat(f: Float?): String = when {
    f == null -> "null"
    f.isNaN() || f.isInfinite() -> "null"
    else -> String.format(Locale.US, "%.6f", f).trimEnd('0').trimEnd('.').ifEmpty { "0" }
}

/** Tiny hand-rolled JSON field readers (same style as Updater's). Pure Kotlin. */
object JsonRead {
    fun strField(json: String, key: String): String? =
        Regex("\"$key\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"").find(json)
            ?.groupValues?.get(1)
            ?.replace("\\n", "\n")?.replace("\\\"", "\"")?.replace("\\\\", "\\")

    fun intField(json: String, key: String): Long? =
        Regex("\"$key\"\\s*:\\s*(-?[0-9]+)").find(json)?.groupValues?.get(1)?.toLongOrNull()

    fun boolField(json: String, key: String): Boolean? =
        Regex("\"$key\"\\s*:\\s*(true|false)").find(json)?.groupValues?.get(1)?.toBoolean()
}

/**
 * MQTT contract v2 (DESIGN.md §1). A lesson travels as two publishes on
 * the broker the add-on already uses:
 *   1. frame topic — the binary JPEG,
 *   2. meta topic — small JSON; its arrival is the commit point.
 * The add-on files the pair into its feedback/boxed lessons and answers
 * on the ack topic with a TRUE filing ack (filed|duplicate|error) —
 * never a mere broker PUBACK.
 */
object ContractV2 {
    const val CAMERA_ID = "phone_camera"
    const val SOURCE_OUT_OF_CAGE = "out_of_cage"
    const val SOURCE_CAGE = "cage"
    const val SOURCE_LEGACY = "legacy"

    fun frameTopic(node: String, eventId: String) =
        "animal_detector/$node/learning/v2/frame/$eventId"

    fun metaTopic(node: String, eventId: String) =
        "animal_detector/$node/learning/v2/meta/$eventId"

    fun ackTopic(node: String, eventId: String) =
        "animal_detector/$node/learning/v2/ack/$eventId"

    /** Where a queued row came from, for the meta message. Rows the v2
     *  app itself creates carry camera_id "phone_camera"; anything older
     *  (migrated from the v0.1.x library) is "legacy". */
    fun sourceFor(e: Example): String =
        if (e.cameraId == CAMERA_ID) SOURCE_OUT_OF_CAGE else SOURCE_LEGACY

    /**
     * Meta JSON for one lesson. The box stays in the phone's native
     * top-left + size frame fractions (the YoloBox shape); the add-on
     * converts to corners when filing.
     */
    fun metaJson(pairingToken: String, e: Example, source: String = sourceFor(e)): String {
        val box = e.box
        require(box != null && box.isValid()) { "a lesson needs a valid box" }
        require(source in listOf(SOURCE_OUT_OF_CAGE, SOURCE_CAGE, SOURCE_LEGACY)) { "bad source" }
        return buildString {
            append("{")
            append("\"event_id\":${jsonStr(e.id)},")
            append("\"type\":\"phone_lesson\",")
            append("\"version\":2,")
            append("\"pairing_token\":${jsonStr(pairingToken)},")
            append("\"captured_at\":${jsonStr(e.capturedAt)},")
            append("\"box\":{\"x\":${jsonFloat(box.x)},\"y\":${jsonFloat(box.y)}," +
                "\"w\":${jsonFloat(box.w)},\"h\":${jsonFloat(box.h)}},")
            append("\"camera_id\":${jsonStr(CAMERA_ID)},")
            append("\"source\":${jsonStr(source)}")
            append("}")
        }
    }

    /** Pairing-verification meta: token check only, box null, files nothing. */
    fun testMetaJson(pairingToken: String, eventId: String, capturedAt: String): String =
        "{\"event_id\":${jsonStr(eventId)},\"type\":\"phone_lesson\",\"version\":2," +
            "\"pairing_token\":${jsonStr(pairingToken)}," +
            "\"captured_at\":${jsonStr(capturedAt)},\"box\":null," +
            "\"camera_id\":${jsonStr(CAMERA_ID)},\"source\":${jsonStr(SOURCE_OUT_OF_CAGE)}," +
            "\"test\":true}"

    /** The add-on's filing ack, parsed tolerantly. */
    data class Ack(
        val status: String?,          // filed | duplicate | error (lesson acks)
        val reason: String? = null,
        val filed: Boolean? = null,   // test acks answer filed:false, test:"ok"
        val testOk: Boolean = false
    )

    fun parseAck(json: String): Ack = Ack(
        status = JsonRead.strField(json, "status"),
        reason = JsonRead.strField(json, "reason"),
        filed = JsonRead.boolField(json, "filed"),
        testOk = JsonRead.strField(json, "test") == "ok"
    )
}
