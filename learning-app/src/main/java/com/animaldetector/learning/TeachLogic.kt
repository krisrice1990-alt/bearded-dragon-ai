package com.animaldetector.learning

import java.security.MessageDigest
import kotlin.math.roundToInt

/**
 * The teach inbox's decision rules as pure functions (the QueueLogic
 * habit): ack → outcome mapping, tombstone handling, display
 * ordering and wording, the pairing fingerprint + wipe decision,
 * and the sync-completion rule. No Android, no I/O — JVM-testable.
 */
object TeachLogic {

    // -- Ack → outcome (SPEC §4.6) ---------------------------------------
    //
    // filed / already_answered complete the answer (a lesson for the
    // question is on file — the phone drops it and never retries);
    // gone completes it too (nothing was learned; the caller shows
    // the plain "that question was cleared" note); error with a
    // permanent reason fails it (no auto-retry); everything else —
    // transient error, unknown status, no ack — keeps it retrying.
    // Permanence is classified by the SHARED QueueLogic function so
    // the two queues can never drift apart on what "permanent" means.

    sealed interface AckOutcome {
        object Complete : AckOutcome
        object CompleteGone : AckOutcome
        data class Failed(val reason: String) : AckOutcome
        object Retry : AckOutcome
    }

    fun outcomeForAck(ack: TeachContract.TeachAck?): AckOutcome = when {
        ack == null -> AckOutcome.Retry
        ack.status == "filed" || ack.status == "already_answered" -> AckOutcome.Complete
        ack.status == "gone" -> AckOutcome.CompleteGone
        ack.status == "error" && QueueLogic.isPermanentReason(ack.reason) ->
            AckOutcome.Failed(ack.reason ?: "the detector refused this answer")
        else -> AckOutcome.Retry
    }

    // -- Tombstones (SPEC §7 + prep §4.2) ---------------------------------
    //
    // A zero-byte payload on either of a question's topics withdraws
    // the whole question. What happens to a composed answer depends
    // on how far it got:
    //  - no answer, or a FAILED one: everything goes, silently.
    //  - composed but never published (answered_pending): DROP the
    //    answer with the question — sending it could only draw an
    //    already_answered, and for a drawn box would silently waste
    //    the user's drawing.
    //  - published, awaiting its ack (answer_sent): the answer stays
    //    queued until its ack resolves it (filed / already_answered
    //    / gone); only the question leaves the Teach list.

    enum class TombstoneAction { DROP_ALL, KEEP_ANSWER }

    fun tombstoneAction(answerState: String?): TombstoneAction = when (answerState) {
        TeachState.ANSWER_SENT -> TombstoneAction.KEEP_ANSWER
        else -> TombstoneAction.DROP_ALL
    }

    /** The answer state a question row is in, for tombstone decisions:
     *  the row's state when it is an answer state, else null. */
    fun answerStateOf(rowState: String): String? = when (rowState) {
        TeachState.ANSWERED_PENDING, TeachState.ANSWER_SENT, TeachState.ANSWER_FAILED -> rowState
        else -> null
    }

    /** May the user (re)compose an answer for a row in this state? */
    fun isAnswerable(rowState: String): Boolean =
        rowState == TeachState.READY || rowState == TeachState.ANSWER_FAILED

    fun isDisplayable(rowState: String): Boolean =
        rowState == TeachState.READY ||
            rowState == TeachState.ANSWERED_PENDING ||
            rowState == TeachState.ANSWER_SENT ||
            rowState == TeachState.ANSWER_FAILED

    // -- Ordering + display wording ---------------------------------------

    /** Newest first by captured_at (ISO strings sort chronologically);
     *  unknown times go last; question id breaks ties deterministically. */
    fun <T> sortNewestFirst(
        items: List<T>,
        capturedAt: (T) -> String?,
        questionId: (T) -> String
    ): List<T> = items.sortedWith(
        compareByDescending<T> { capturedAt(it) ?: "" }.thenByDescending { questionId(it) }
    )

    /** SPEC §11 queue honesty line; null when everything is shown. */
    fun queueTotalsLine(awaiting: Int, pushed: Int): String? =
        if (awaiting > pushed) "Showing $pushed of $awaiting — the rest come as you answer"
        else null

    /** The near-miss confidence in plain words (SPEC §11), with the
     *  number said the way the app says percentages. Never invents a
     *  number: null confidence ⇒ the words stand alone. */
    fun confidenceText(confidence: Double?, petDisplay: String): String {
        if (confidence == null) return "The AI wasn't sure about this one."
        val pct = (confidence * 100).roundToInt().coerceIn(0, 100)
        return "The AI wasn't sure — it was only about $pct% sure this was $petDisplay."
    }

    /** "2026-10-27T08:15:00" → "2026-10-27 08:15". Null ⇒ honest unknown. */
    fun displayTime(capturedAt: String?): String {
        if (capturedAt.isNullOrBlank()) return "Time unknown"
        val t = capturedAt.trim().removeSuffix("Z").replace('T', ' ')
        return if (t.length >= 16) t.substring(0, 16) else t
    }

    /** Answer state in the same honest words the lesson queue uses. */
    fun answerStateLabel(rowState: String, lastError: String?): String? = when (rowState) {
        TeachState.ANSWERED_PENDING -> "answer waiting to send"
        TeachState.ANSWER_SENT -> "sent — waiting for the detector to confirm"
        TeachState.ANSWER_FAILED -> "failed — ${lastError ?: "the detector refused this answer"}"
        else -> null
    }

    // -- Stale pairing (SPEC §11) ------------------------------------------
    //
    // A question whose sealed picture persistently fails verification
    // while a pairing exists and NOTHING opens means the pairing is
    // stale (e.g. the token was rotated in the panel): surface the
    // existing "connect again from Home Assistant" state.

    fun stalePairingSuspected(openableCount: Int, unopenableCount: Int): Boolean =
        unopenableCount > 0 && openableCount == 0

    // -- Pairing fingerprint + wipe decision (prep §5.2) -------------------
    //
    // Fingerprint = SHA-256 over token|node|host|port (never the
    // token itself). Teach data is pairing-bound at rest: a
    // fingerprint CHANGE wipes it; re-storing the SAME pairing must
    // not; clearing the pairing wipes unconditionally.

    fun pairingFingerprint(pairing: Pairing): String = pairingFingerprint(
        pairing.pairingToken, pairing.node, pairing.mqttHost, pairing.mqttPort)

    fun pairingFingerprint(token: String, node: String, host: String, port: Int): String {
        val digest = MessageDigest.getInstance("SHA-256")
            .digest("$token|$node|$host|$port".toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    /** Decide a wipe for a pairing event. [storedFingerprint] is the
     *  one the teach store was built under ("" = none yet);
     *  [incomingFingerprint] is the new pairing's, or null when the
     *  pairing is being cleared. */
    fun shouldWipeTeach(storedFingerprint: String, incomingFingerprint: String?): Boolean =
        if (incomingFingerprint == null) true // clearPairing: unconditional
        else storedFingerprint.isNotEmpty() && storedFingerprint != incomingFingerprint
}

/** Teach question row states (prep §1.2, on the question row itself). */
object TeachState {
    const val AWAITING_META = "awaiting_meta"     // sealed bytes held, no meta yet
    const val AWAITING_FRAME = "awaiting_frame"   // meta held, no sealed bytes yet
    const val READY = "ready"                     // both held, picture opens
    const val UNOPENABLE = "unopenable"           // both held, picture fails verification
    const val ANSWERED_PENDING = "answered_pending" // answer composed, never published
    const val ANSWER_SENT = "answer_sent"           // answer published, awaiting its ack
    const val ANSWER_FAILED = "answer_failed"       // permanent error ack; reason on the row
}

/**
 * Sync-completion rule (SPEC §11, interop answer Q2 — guaranteed):
 * `pushed` in any queue message equals, at publish time, exactly the
 * number of live published question+meta pairs a fresh subscriber
 * will be offered, and question/meta publishes + tombstones precede
 * the queue message in every pass. So a run whose count of DISTINCT
 * received question+meta pairs equals the `pushed` of the MOST
 * RECENT queue message received holds the complete set as of that
 * message. Reconcile against the LATEST queue message, never the
 * first; a safety timeout is only a backstop for stalled transport.
 */
class SyncTracker {
    private val questionPayloads = mutableSetOf<String>()
    private val metaPayloads = mutableSetOf<String>()
    private var latestPushed: Int? = null

    fun onQuestion(questionId: String, tombstone: Boolean) {
        if (tombstone) {
            questionPayloads.remove(questionId)
            metaPayloads.remove(questionId)
        } else questionPayloads.add(questionId)
    }

    fun onMeta(questionId: String, tombstone: Boolean) {
        if (tombstone) {
            questionPayloads.remove(questionId)
            metaPayloads.remove(questionId)
        } else metaPayloads.add(questionId)
    }

    fun onQueue(pushed: Int) {
        latestPushed = pushed
    }

    /** Distinct live pairs received this run (both halves, not withdrawn). */
    fun livePairs(): Int = questionPayloads.intersect(metaPayloads).size

    fun isComplete(): Boolean {
        val pushed = latestPushed ?: return false
        return livePairs() == pushed
    }
}
