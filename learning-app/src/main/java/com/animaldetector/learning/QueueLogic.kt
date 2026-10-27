package com.animaldetector.learning

import java.io.File

/**
 * The v2 send-queue state machine, as pure functions so the rules are
 * JVM-unit-testable (DESIGN.md §1 ack rules):
 *  - a lesson may be sent only when the user confirmed it and drew a box;
 *  - publishing alone NEVER settles a lesson — only the add-on's filing
 *    ack does (`filed`, or `duplicate` for a retry after a lost ack);
 *  - no ack ⇒ the row stays "sent — waiting for confirmation" and is
 *    retried later with the SAME event_id;
 *  - an `error` ack with a permanent reason (bad token/box/oversize…)
 *    marks the row failed with the reason shown; retrying won't help.
 */
object QueueLogic {

    /** Reasons the add-on reports that no retry can fix. Matched loosely:
     *  the reason string starts with one of these (case-insensitive). */
    private val PERMANENT_PREFIXES = listOf(
        "bad token", "pairing", "bad box", "invalid box", "box",
        "oversize", "too large", "oversized", "bad meta", "bad image",
        "invalid meta", "malformed"
    )

    fun isPermanentReason(reason: String?): Boolean {
        val r = reason?.trim()?.lowercase() ?: return false
        if (r.isEmpty()) return false
        return PERMANENT_PREFIXES.any { r.startsWith(it) }
    }

    /** May this row go out on the next send run? (File existence is the
     *  sender's Android-side check on top of this.) */
    fun sendable(e: Example): Boolean =
        e.syncState != Example.SYNC_ACKED &&
            e.syncState != Example.SYNC_FAILED &&
            e.confirmedLabel == Labels.BEARDED_DRAGON &&
            e.box != null && e.box.isValid() &&
            Labels.isVerified(e.verification)

    fun waitingCount(rows: List<Example>): Int = rows.count { sendable(it) }

    /** The row as a send attempt starts: state sent, attempt counted. */
    fun beginAttempt(e: Example): Example =
        e.copy(syncState = Example.SYNC_SENT, syncAttempts = e.syncAttempts + 1)

    sealed interface Outcome {
        /** Add-on confirmed the lesson is filed (filed or duplicate). */
        object Settled : Outcome
        /** Permanent error ack: stop retrying, show the reason. */
        data class Failed(val reason: String) : Outcome
        /** No ack (or a transient error): stay sent-unconfirmed, retry later. */
        object Unconfirmed : Outcome
    }

    fun outcomeFor(ack: ContractV2.Ack?): Outcome = when {
        ack == null -> Outcome.Unconfirmed
        ack.status == "filed" || ack.status == "duplicate" -> Outcome.Settled
        ack.status == "error" && isPermanentReason(ack.reason) ->
            Outcome.Failed(ack.reason ?: "the detector refused this photo")
        ack.status == "error" -> Outcome.Unconfirmed
        else -> Outcome.Unconfirmed
    }

    /** Apply an outcome to the row (the sender persists this + deletes
     *  the local photo file when the outcome is Settled). */
    fun applyOutcome(e: Example, outcome: Outcome): Example = when (outcome) {
        is Outcome.Settled -> e.copy(syncState = Example.SYNC_ACKED, lastError = null)
        is Outcome.Failed -> e.copy(syncState = Example.SYNC_FAILED, lastError = outcome.reason)
        is Outcome.Unconfirmed -> e.copy(
            syncState = Example.SYNC_SENT,
            lastError = "sent — waiting for the detector to confirm"
        )
    }

    /** Human label for a row's state, used by the queue screen. */
    fun stateLabel(e: Example): String = when (e.syncState) {
        Example.SYNC_PENDING -> "waiting to send"
        Example.SYNC_SENT -> "sent — waiting for the detector to confirm"
        Example.SYNC_ACKED -> "sent ✓"
        Example.SYNC_FAILED -> "failed — ${e.lastError ?: "the detector refused this photo"}"
        else -> e.syncState
    }

    /** Acked rows age out of the queue list after this long. */
    const val ACKED_RETENTION_MS = 7L * 24 * 60 * 60 * 1000

    fun isAgedOutAcked(e: Example, nowMs: Long): Boolean {
        if (e.syncState != Example.SYNC_ACKED) return false
        val filedMs = parseIsoMs(e.capturedAt) ?: return false
        return nowMs - filedMs > ACKED_RETENTION_MS
    }

    private fun parseIsoMs(iso: String): Long? = try {
        val df = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", java.util.Locale.US)
        df.timeZone = java.util.TimeZone.getTimeZone("UTC")
        df.parse(iso)?.time
    } catch (e: Exception) {
        null
    }
}

/** Send-copy preparation limits (DESIGN.md §1): downscale to at most
 *  1920 px on the long side and at most 1 MB on the wire. The sizing
 *  math is pure; the JPEG work lives in PhotoPrep (Android). */
object SendSizing {
    const val MAX_DIMENSION = 1920
    const val MAX_BYTES = 1_000_000

    /** Target size for a srcW x srcH image: unchanged when already within
     *  the cap, otherwise scaled so the long side is MAX_DIMENSION. */
    fun targetSize(srcW: Int, srcH: Int): Pair<Int, Int> {
        if (srcW <= 0 || srcH <= 0) return srcW to srcH
        val longest = maxOf(srcW, srcH)
        if (longest <= MAX_DIMENSION) return srcW to srcH
        val scale = MAX_DIMENSION.toDouble() / longest.toDouble()
        return (srcW * scale).toInt().coerceAtLeast(1) to
            (srcH * scale).toInt().coerceAtLeast(1)
    }

    /** JPEG quality ladder: start at 80, step down, then shrink. The
     *  caller walks this until the copy fits or the ladder runs out. */
    val QUALITY_LADDER = listOf(80, 60, 45, 30)

    fun fits(bytes: Int): Boolean = bytes in 1..MAX_BYTES

    /** File-level guard the sender applies before publishing a frame. */
    fun fileFits(file: File): Boolean = file.isFile && fits(file.length().toInt())
}
