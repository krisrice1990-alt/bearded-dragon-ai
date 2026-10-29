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

    /** One local teach row, reduced to what the sweep decides on. */
    data class SweepRow(
        val id: String,
        val state: String,
        val requested: Boolean,
        val withdrawn: Boolean,
    )

    /** Post-check reconciliation (v0.4.8): after a run that heard the
     *  queue message, a local question still in a waiting state whose
     *  id never arrived this run is one the add-on no longer
     *  publishes — answered or deleted on the HA side, its retraction
     *  missed (the add-on's sync forgets its published set across
     *  restarts, so a tombstone can be lost for good). Dropping it
     *  here is safe: anything still live is retained and arrives
     *  again next check, and rows carrying the owner's work — an
     *  answer in any state, a picture the owner requested, a
     *  withdrawn answer shell — are never swept. */
    fun sweepCandidates(rows: List<SweepRow>, liveIds: Set<String>): List<String> =
        rows.filter { row ->
            row.id !in liveIds && !row.requested && !row.withdrawn &&
                (row.state == TeachState.AWAITING_META ||
                    row.state == TeachState.AWAITING_FRAME ||
                    row.state == TeachState.READY ||
                    row.state == TeachState.UNOPENABLE)
        }.map { it.id }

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

    /** What the user answered, in plain words (v0.4.7) — shown
     *  beside the AI's confidence line on an answered row, so the
     *  pair reads "the AI was 45% sure / you said not Spike".
     *  Null when there is no composed answer to describe (no
     *  verdict yet, or a verdict word this app doesn't know). */
    fun answerSummary(verdict: String?, petDisplay: String): String? = when (verdict) {
        TeachContract.VERDICT_YES -> "You said: yes — that's $petDisplay"
        TeachContract.VERDICT_NO -> "You said: not $petDisplay"
        TeachContract.VERDICT_BOXED -> "You drew the box"
        else -> null
    }

    // -- Requested rows (SPEC §14.4) ---------------------------------------
    //
    // A requested picture is NOT an AI question: the AI never flagged
    // it, so the questions' confidence wording would lie about it
    // (and its confidence is null by spec). It gets its own words.

    fun requestedTitle(): String = "The picture you asked for"

    fun requestedSubtitle(capturedAt: String?): String =
        "From the detector's camera, ${displayTime(capturedAt)} — " +
            "the AI didn't flag this one; you're teaching it directly."

    /** Is this row pinned to the top of the inbox? An unresolved
     *  requested row (not answered yet — a permanently FAILED answer
     *  still counts as unresolved: the owner may redraw the box)
     *  stays on top until it is answered or tombstoned away. */
    fun isPinnedRequested(requested: Boolean, rowState: String): Boolean =
        requested && (answerStateOf(rowState) == null ||
            rowState == TeachState.ANSWER_FAILED)

    /** Inbox order: pinned requested rows first (newest first among
     *  themselves), then everything else in the usual newest-first
     *  order. A requested row's captured_at alone would bury it
     *  under newer questions — the exact picture the owner stopped
     *  to ask for stays on top until resolved. */
    fun <T> sortInboxRows(
        items: List<T>,
        requested: (T) -> Boolean,
        rowState: (T) -> String,
        capturedAt: (T) -> String?,
        questionId: (T) -> String
    ): List<T> {
        val pinned = items.filter { isPinnedRequested(requested(it), rowState(it)) }
        val rest = items.filterNot { isPinnedRequested(requested(it), rowState(it)) }
        return sortNewestFirst(pinned, capturedAt, questionId) +
            sortNewestFirst(rest, capturedAt, questionId)
    }

    // -- Teach on demand: the request state machine (SPEC §14) -----------
    //
    // ONE outstanding request at a time, persisted in TeachDb (never
    // just in memory — the app can die mid-wait). Keyed on the
    // phone's request_id; the item it produces is keyed on its
    // question_id; the `sent` status's question_id is the link.
    //
    // The deadline is 90 s from the tap: every other bound in this
    // app prices a message that already exists at the broker, but a
    // request prices a live camera grab + seal + publish on the
    // detector's own hardware — the slowest single operation in the
    // system — so the wait shares the horizon of the session run
    // cap (TeachSync RUN_CAP_MS). Expiry is lazy: whoever observes
    // the phase (the list render, a session) applies the timeout
    // exit. A picture that arrives after the deadline still rows in
    // as a requested entry — it is meta-flagged, needs no request
    // state to be filed, and is never dropped.

    /** How long a picture request may stay outstanding (see above). */
    const val REQUEST_TIMEOUT_MS = 90_000L

    /** The plain timeout line, left as the request note on expiry. */
    const val REQUEST_TIMEOUT_NOTE = "The detector didn't send a picture — try again"
    const val REQUEST_NO_PICTURE_DEFAULT =
        "The detector couldn't get a picture just now — check the camera."
    const val REQUEST_RATE_LIMITED_DEFAULT = "Too soon — give it a few seconds and try again."
    const val REQUEST_ERROR_DEFAULT = "Something went wrong at the detector — try again."

    /** One outstanding picture request, as persisted in teach_state. */
    data class TeachRequest(
        val requestId: String,
        val requestedAtMs: Long,
        /** The item id once the add-on said `sent`; null until then. */
        val questionId: String? = null
    )

    enum class RequestPhase {
        IDLE,          // no request outstanding
        WAITING_REPLY, // published (or to be replayed); no status yet
        WAITING_ITEM,  // `sent` heard; the item itself is on its way
        EXPIRED        // past the deadline, unresolved
    }

    fun requestPhase(request: TeachRequest?, nowMs: Long): RequestPhase = when {
        request == null -> RequestPhase.IDLE
        nowMs - request.requestedAtMs > REQUEST_TIMEOUT_MS -> RequestPhase.EXPIRED
        request.questionId != null -> RequestPhase.WAITING_ITEM
        else -> RequestPhase.WAITING_REPLY
    }

    /** The button is locked exactly while a request is outstanding
     *  and unexpired — the double-tap lock is this phase check. */
    fun isRequestWaiting(request: TeachRequest?, nowMs: Long): Boolean =
        requestPhase(request, nowMs).let {
            it == RequestPhase.WAITING_REPLY || it == RequestPhase.WAITING_ITEM
        }

    /** What a tap on the request button does: mint a new request
     *  when idle (an expired one is retired by the same tap), or
     *  replay the outstanding one — never a second request. */
    sealed interface TapAction {
        data class Mint(val request: TeachRequest) : TapAction
        data class Replay(val request: TeachRequest) : TapAction
    }

    fun requestTap(request: TeachRequest?, nowMs: Long, newId: String): TapAction =
        when (requestPhase(request, nowMs)) {
            RequestPhase.WAITING_REPLY, RequestPhase.WAITING_ITEM ->
                TapAction.Replay(request!!)
            RequestPhase.IDLE, RequestPhase.EXPIRED ->
                TapAction.Mint(TeachRequest(newId, nowMs))
        }

    /** May this run (re)publish the outstanding request? Exactly
     *  once per run, only while it is unresolved and unexpired —
     *  replays are idempotent add-on-side (SPEC §14.2): the
     *  recorded status comes back, never a second frame grab. */
    fun shouldReplayRequest(
        request: TeachRequest?,
        nowMs: Long,
        replayedThisRun: Boolean
    ): Boolean = !replayedThisRun && isRequestWaiting(request, nowMs)

    /** A request status → what it does to the wait. */
    sealed interface RequestOutcome {
        /** Unknown status, malformed status, or a `sent` with no
         *  usable question_id: the wait is unchanged. */
        object StillWaiting : RequestOutcome
        /** `sent`: the item follows via the normal retained publish. */
        data class Sent(val questionId: String) : RequestOutcome
        /** Terminal outcomes: the wait ends, the note is shown. */
        data class NoPicture(val note: String) : RequestOutcome
        data class RateLimited(val note: String) : RequestOutcome
        data class FailedPermanent(val note: String) : RequestOutcome
        data class TransientError(val note: String) : RequestOutcome
    }

    fun outcomeForRequestStatus(
        status: TeachContract.TeachRequestStatus?
    ): RequestOutcome = when {
        status == null -> RequestOutcome.StillWaiting
        status.status == TeachContract.STATUS_SENT -> {
            val qid = status.questionId
            if (qid != null && TeachContract.isValidQuestionId(qid)) {
                RequestOutcome.Sent(qid)
            } else RequestOutcome.StillWaiting
        }
        status.status == TeachContract.STATUS_NO_PICTURE ->
            RequestOutcome.NoPicture(status.reason ?: REQUEST_NO_PICTURE_DEFAULT)
        status.status == TeachContract.STATUS_RATE_LIMITED ->
            RequestOutcome.RateLimited(status.reason ?: REQUEST_RATE_LIMITED_DEFAULT)
        status.status == TeachContract.STATUS_ERROR ->
            // Same permanence discipline as everywhere: the SHARED
            // classifier. A pairing reason carries the connect-again
            // words verbatim, which is the app's stale-pairing
            // surface — the note shows them unchanged.
            if (QueueLogic.isPermanentReason(status.reason)) {
                RequestOutcome.FailedPermanent(status.reason ?: REQUEST_ERROR_DEFAULT)
            } else {
                RequestOutcome.TransientError(status.reason ?: REQUEST_ERROR_DEFAULT)
            }
        else -> RequestOutcome.StillWaiting // unknown status word: ignored by design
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

    /** Ids that arrived this run on either half and were not
     *  tombstoned — the live set exactly as this run saw it. */
    fun liveIds(): Set<String> = questionPayloads union metaPayloads

    /** Whether any queue message arrived this run. A run that heard
     *  one holds the add-on's current totals, so its live set is a
     *  meaningful picture of what the add-on still publishes. */
    fun hasQueue(): Boolean = latestPushed != null

    fun isComplete(): Boolean {
        val pushed = latestPushed ?: return false
        return livePairs() == pushed
    }
}
