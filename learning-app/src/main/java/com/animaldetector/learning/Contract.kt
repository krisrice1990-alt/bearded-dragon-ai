package com.animaldetector.learning

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/** One learning example. Contract fields first, then phone-local fields. Pure Kotlin. */
data class Example(
    val id: String,                                  // event_id (uuid4), dedupe key
    val capturedAt: String,                          // ISO-8601 UTC
    val confirmedLabel: String,                      // bearded_dragon | no_dragon
    val behaviourTag: String? = null,
    val box: YoloBox? = null,                        // null iff no_dragon
    val border: YoloBox? = null,                     // enclosure border (local-only, v0.1.6)
    val cameraId: String = "camera.terrarium",
    val modelName: String? = null,
    val modelVersion: String? = null,
    val aiPrediction: String? = null,
    val aiConfidence: Float? = null,
    val verification: String = Labels.UNCONFIRMED,   // confirmed|corrected|unconfirmed
    val notes: String = "",
    // local-only fields (never in the contract JSON except via metadata.csv)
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

/** Builds the exact contract JSON for one learning example. Implements docs/LEARNING_CONTRACT.md. */
object ContractJson {

    fun exampleJson(e: Example): String {
        require(e.confirmedLabel in Labels.CONFIRMED_LABELS) { "bad confirmed_label" }
        require(Labels.isValidBehaviourTag(e.behaviourTag)) { "bad behaviour_tag" }
        require(e.verification in Labels.VERIFICATIONS) { "bad verification" }
        // Box is null iff no_dragon; a dragon record without a box sends null too.
        val box = if (e.confirmedLabel == Labels.NO_DRAGON) null else e.box
        if (box != null) require(box.isValid()) { "box out of range" }
        if (e.aiConfidence != null) require(e.aiConfidence in 0f..1f) { "confidence out of range" }

        val boxJson = if (box == null) "null" else
            "{\"x\":${jsonFloat(box.x)},\"y\":${jsonFloat(box.y)},\"w\":${jsonFloat(box.w)},\"h\":${jsonFloat(box.h)}}"

        return buildString {
            append("{")
            append("\"event_id\":${jsonStr(e.id)},")
            append("\"type\":\"learning_example\",")
            append("\"version\":1,")
            append("\"captured_at\":${jsonStr(e.capturedAt)},")
            append("\"confirmed_label\":${jsonStr(e.confirmedLabel)},")
            append("\"behaviour_tag\":${jsonStr(e.behaviourTag)},")
            append("\"box\":$boxJson,")
            append("\"camera_id\":${jsonStr(e.cameraId)},")
            append("\"model_name\":${jsonStr(e.modelName)},")
            append("\"model_version\":${jsonStr(e.modelVersion)},")
            append("\"ai_prediction\":${jsonStr(e.aiPrediction)},")
            append("\"ai_confidence\":${jsonFloat(e.aiConfidence)},")
            append("\"verification\":${jsonStr(e.verification)},")
            append("\"notes\":${jsonStr(e.notes)},")
            append("\"image_included\":false")
            append("}")
        }
    }

    fun statusJson(totalExamples: Int, pendingUploads: Int, lastSyncAt: String?, appVersion: String): String =
        "{\"type\":\"learning_status\",\"version\":1,\"app_device\":\"learning_app\"," +
            "\"total_examples\":$totalExamples,\"pending_uploads\":$pendingUploads," +
            "\"last_sync_at\":${jsonStr(lastSyncAt)},\"app_version\":${jsonStr(appVersion)}}"

    fun inboxTopic(cameraEntity: String) = "animal_detector/${nodeSlug(cameraEntity)}/learning/inbox"
    fun statusTopic(cameraEntity: String) = "animal_detector/${nodeSlug(cameraEntity)}/learning/status"
}
