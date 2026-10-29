package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Teach decision rules (SPEC §4.6/§7/§11, prep §2/§4/§5.2):
 *  ack outcomes, tombstones, ordering, wording, fingerprint wipe,
 *  and the sync-completion rule. */
class TeachLogicTest {

    private fun ack(
        status: String?,
        reason: String? = null,
        filed: Boolean? = null
    ) = TeachContract.TeachAck("q1", status, filed, reason)

    // -- ack outcomes -----------------------------------------------------

    @Test fun filedAndAlreadyAnsweredComplete() {
        assertEquals(TeachLogic.AckOutcome.Complete,
            TeachLogic.outcomeForAck(ack("filed", filed = true)))
        // already_answered carries filed:true in the spec — someone
        // filed it; the phone drops the question and does not retry.
        assertEquals(TeachLogic.AckOutcome.Complete,
            TeachLogic.outcomeForAck(ack("already_answered", filed = true)))
    }

    @Test fun goneCompletesToo() {
        assertEquals(TeachLogic.AckOutcome.CompleteGone,
            TeachLogic.outcomeForAck(ack("gone", filed = false)))
    }

    @Test fun permanentErrorsFail() {
        assertTrue(TeachLogic.outcomeForAck(
            ack("error", reason = "pairing token not recognised — connect again from Home Assistant")
        ) is TeachLogic.AckOutcome.Failed)
        assertTrue(TeachLogic.outcomeForAck(
            ack("error", reason = "box x out of range")) is TeachLogic.AckOutcome.Failed)
        assertTrue(TeachLogic.outcomeForAck(
            ack("error", reason = "bad meta: unknown field")) is TeachLogic.AckOutcome.Failed)
        assertTrue(TeachLogic.outcomeForAck(
            ack("error", reason = "malformed answer")) is TeachLogic.AckOutcome.Failed)
        val failed = TeachLogic.outcomeForAck(
            ack("error", reason = "box w must be > 0")) as TeachLogic.AckOutcome.Failed
        assertEquals("box w must be > 0", failed.reason)
    }

    @Test fun transientAndMissingAcksRetry() {
        assertEquals(TeachLogic.AckOutcome.Retry,
            TeachLogic.outcomeForAck(ack("error", reason = "storage busy, try again")))
        assertEquals(TeachLogic.AckOutcome.Retry, TeachLogic.outcomeForAck(null))
        assertEquals(TeachLogic.AckOutcome.Retry, TeachLogic.outcomeForAck(ack("surprise")))
        assertEquals(TeachLogic.AckOutcome.Retry, TeachLogic.outcomeForAck(ack(null)))
    }

    @Test fun permanenceIsTheSharedLessonClassifier() {
        // The teach outcome mapper must classify with the SAME
        // function the lesson queue uses (prep §2.3) — pin it.
        for (reason in listOf("pairing x", "bad token", "bad box: y", "box z",
            "bad meta", "malformed", "too large", "oversize frame", "bad image")) {
            assertTrue("should be permanent: $reason", QueueLogic.isPermanentReason(reason))
        }
        assertFalse(QueueLogic.isPermanentReason("could not save right now"))
    }

    // -- tombstones ---------------------------------------------------------

    @Test fun tombstoneActions() {
        // No answer yet, or a failed one: everything goes, silently.
        assertEquals(TeachLogic.TombstoneAction.DROP_ALL,
            TeachLogic.tombstoneAction(null))
        assertEquals(TeachLogic.TombstoneAction.DROP_ALL,
            TeachLogic.tombstoneAction(TeachState.ANSWER_FAILED))
        // Composed but never published: the answer is DROPPED with
        // the question (it could only draw an already_answered).
        assertEquals(TeachLogic.TombstoneAction.DROP_ALL,
            TeachLogic.tombstoneAction(TeachState.ANSWERED_PENDING))
        // Published, awaiting its ack: the ack resolves it.
        assertEquals(TeachLogic.TombstoneAction.KEEP_ANSWER,
            TeachLogic.tombstoneAction(TeachState.ANSWER_SENT))
    }

    @Test fun answerStateExtraction() {
        assertEquals(TeachState.ANSWER_SENT, TeachLogic.answerStateOf(TeachState.ANSWER_SENT))
        assertEquals(TeachState.ANSWERED_PENDING, TeachLogic.answerStateOf(TeachState.ANSWERED_PENDING))
        assertEquals(TeachState.ANSWER_FAILED, TeachLogic.answerStateOf(TeachState.ANSWER_FAILED))
        assertNull(TeachLogic.answerStateOf(TeachState.READY))
        assertNull(TeachLogic.answerStateOf(TeachState.AWAITING_META))
    }

    @Test fun answerableAndDisplayableStates() {
        assertTrue(TeachLogic.isAnswerable(TeachState.READY))
        assertTrue(TeachLogic.isAnswerable(TeachState.ANSWER_FAILED)) // redraw after a box rejection
        assertFalse(TeachLogic.isAnswerable(TeachState.ANSWERED_PENDING))
        assertFalse(TeachLogic.isAnswerable(TeachState.ANSWER_SENT))
        assertFalse(TeachLogic.isAnswerable(TeachState.UNOPENABLE))
        assertTrue(TeachLogic.isDisplayable(TeachState.READY))
        assertTrue(TeachLogic.isDisplayable(TeachState.ANSWER_SENT))
        assertFalse(TeachLogic.isDisplayable(TeachState.AWAITING_META))
        assertFalse(TeachLogic.isDisplayable(TeachState.AWAITING_FRAME))
        assertFalse(TeachLogic.isDisplayable(TeachState.UNOPENABLE))
    }

    // -- ordering + wording ---------------------------------------------------

    private data class Row(val at: String?, val id: String)

    @Test fun newestFirstOrdering() {
        val rows = listOf(
            Row("2026-10-27T08:15:00", "q_old"),
            Row(null, "q_unknown"),
            Row("2026-10-27T09:30:00", "q_new"),
            Row("2026-10-27T08:15:00", "q_old_b"))
        val sorted = TeachLogic.sortNewestFirst(rows, { it.at }, { it.id })
        assertEquals(listOf("q_new", "q_old_b", "q_old", "q_unknown"), sorted.map { it.id })
        // Both arrival orders of frame/meta converge on the same list:
        // sorting depends only on the meta's captured_at.
    }

    @Test fun queueTotalsLine() {
        assertEquals("Showing 20 of 37 — the rest come as you answer",
            TeachLogic.queueTotalsLine(37, 20))
        assertNull(TeachLogic.queueTotalsLine(20, 20))
        assertNull(TeachLogic.queueTotalsLine(5, 5))
        assertNull(TeachLogic.queueTotalsLine(0, 0))
    }

    @Test fun confidenceWording() {
        val withPct = TeachLogic.confidenceText(0.31, "Biscuit")
        assertTrue(withPct.contains("wasn't sure"))
        assertTrue(withPct.contains("31%"))
        assertTrue(withPct.contains("Biscuit"))
        val noPct = TeachLogic.confidenceText(null, "Biscuit")
        assertTrue(noPct.contains("wasn't sure"))
        assertFalse(noPct.contains("%"))
        assertTrue(TeachLogic.confidenceText(0.0, "Biscuit").contains("0%"))
        assertTrue(TeachLogic.confidenceText(1.0, "Biscuit").contains("100%"))
    }

    @Test fun displayTimeFormatting() {
        assertEquals("2026-10-27 08:15", TeachLogic.displayTime("2026-10-27T08:15:00"))
        assertEquals("2026-10-27 08:15", TeachLogic.displayTime("2026-10-27T08:15:00Z"))
        assertEquals("Time unknown", TeachLogic.displayTime(null))
        assertEquals("Time unknown", TeachLogic.displayTime(""))
    }

    @Test fun answerStateLabelsMirrorLessonWording() {
        assertEquals("answer waiting to send",
            TeachLogic.answerStateLabel(TeachState.ANSWERED_PENDING, null))
        assertEquals("sent — waiting for the detector to confirm",
            TeachLogic.answerStateLabel(TeachState.ANSWER_SENT, null))
        assertEquals("failed — box w must be > 0",
            TeachLogic.answerStateLabel(TeachState.ANSWER_FAILED, "box w must be > 0"))
        assertNull(TeachLogic.answerStateLabel(TeachState.READY, null))
    }

    @Test fun answerSummaryWords() {
        assertEquals("You said: yes — that's Biscuit",
            TeachLogic.answerSummary(TeachContract.VERDICT_YES, "Biscuit"))
        assertEquals("You said: not Biscuit",
            TeachLogic.answerSummary(TeachContract.VERDICT_NO, "Biscuit"))
        assertEquals("You drew the box",
            TeachLogic.answerSummary(TeachContract.VERDICT_BOXED, "Biscuit"))
        assertNull(TeachLogic.answerSummary(null, "Biscuit"))
        assertNull(TeachLogic.answerSummary("shrug", "Biscuit"))
    }

    // -- stale pairing ---------------------------------------------------------

    @Test fun stalePairingSignal() {
        assertTrue(TeachLogic.stalePairingSuspected(openableCount = 0, unopenableCount = 2))
        assertTrue(TeachLogic.stalePairingSuspected(openableCount = 0, unopenableCount = 1))
        assertFalse(TeachLogic.stalePairingSuspected(openableCount = 1, unopenableCount = 2))
        assertFalse(TeachLogic.stalePairingSuspected(openableCount = 0, unopenableCount = 0))
        assertFalse(TeachLogic.stalePairingSuspected(openableCount = 3, unopenableCount = 0))
    }

    // -- fingerprint + wipe -------------------------------------------------------

    @Test fun fingerprintShapeAndSensitivity() {
        val fp = TeachLogic.pairingFingerprint("tok", "node", "host", 1883)
        assertEquals(64, fp.length)
        assertTrue(fp.all { it in '0'..'9' || it in 'a'..'f' })
        assertEquals(fp, TeachLogic.pairingFingerprint("tok", "node", "host", 1883))
        assertFalse(fp == TeachLogic.pairingFingerprint("tok2", "node", "host", 1883))
        assertFalse(fp == TeachLogic.pairingFingerprint("tok", "node2", "host", 1883))
        assertFalse(fp == TeachLogic.pairingFingerprint("tok", "node", "host2", 1883))
        assertFalse(fp == TeachLogic.pairingFingerprint("tok", "node", "host", 8883))
    }

    @Test fun wipeDecisions() {
        // Re-storing the SAME pairing must NOT nuke the inbox.
        assertFalse(TeachLogic.shouldWipeTeach("abc", "abc"))
        // A changed fingerprint wipes.
        assertTrue(TeachLogic.shouldWipeTeach("abc", "def"))
        // Nothing stored yet: nothing to wipe.
        assertFalse(TeachLogic.shouldWipeTeach("", "abc"))
        // Clearing the pairing wipes unconditionally.
        assertTrue(TeachLogic.shouldWipeTeach("abc", null))
        assertTrue(TeachLogic.shouldWipeTeach("", null))
    }

    // -- sync completion (SPEC §11 / Q2) -------------------------------------------

    @Test fun completionNeedsLatestQueueMessage() {
        val t = SyncTracker()
        assertFalse(t.isComplete()) // no queue message yet
        t.onQueue(2)
        assertFalse(t.isComplete())
        t.onQuestion("q1", tombstone = false)
        t.onMeta("q1", tombstone = false)
        assertFalse(t.isComplete()) // one pair of two
        t.onQuestion("q2", tombstone = false)
        t.onMeta("q2", tombstone = false)
        assertTrue(t.isComplete())
        // A new pass lands mid-session: reconcile against the LATEST
        // queue message, not the first.
        t.onQueue(3)
        assertFalse(t.isComplete())
        t.onQuestion("q3", tombstone = false)
        t.onMeta("q3", tombstone = false)
        assertTrue(t.isComplete())
    }

    @Test fun completionCountsDistinctPairsOnly() {
        val t = SyncTracker()
        t.onQueue(1)
        t.onQuestion("q1", tombstone = false)
        t.onQuestion("q1", tombstone = false) // redelivery isn't a second pair
        assertFalse(t.isComplete())
        t.onMeta("q1", tombstone = false)
        assertTrue(t.isComplete())
        assertEquals(1, t.livePairs())
    }

    @Test fun completionTombstonesRemovePairs() {
        val t = SyncTracker()
        t.onQueue(1)
        t.onQuestion("q1", tombstone = false)
        t.onMeta("q1", tombstone = false)
        t.onQuestion("q2", tombstone = false)
        t.onMeta("q2", tombstone = false)
        assertFalse(t.isComplete()) // 2 live pairs vs pushed 1: a stale pass
        t.onQuestion("q2", tombstone = true)
        assertTrue(t.isComplete())
        // Meta-only tombstone withdraws the pair just the same.
        val t2 = SyncTracker()
        t2.onQueue(0)
        t2.onQuestion("q9", tombstone = false)
        t2.onMeta("q9", tombstone = false)
        assertFalse(t2.isComplete())
        t2.onMeta("q9", tombstone = true)
        assertTrue(t2.isComplete())
    }

    @Test fun completionAtZeroPushed() {
        val t = SyncTracker()
        t.onQueue(0)
        assertTrue(t.isComplete())
    }

    // -- Teach on demand: requested rows (SPEC §14) -------------------------

    @Test fun requestedWordingNeverBorrowsTheQuestions() {
        assertEquals("The picture you asked for", TeachLogic.requestedTitle())
        val sub = TeachLogic.requestedSubtitle("2026-10-27T21:05:00")
        assertTrue(sub.contains("From the detector's camera"))
        assertTrue(sub.contains("2026-10-27 21:05"))
        assertTrue(sub.contains("didn't flag"))
        // The honesty fence: no AI-uncertainty wording, no invented %.
        assertFalse(sub.contains("wasn't sure"))
        assertFalse(sub.contains("%"))
        assertTrue(TeachLogic.requestedSubtitle(null).contains("Time unknown"))
    }

    private data class InboxRow(
        val requested: Boolean, val state: String, val at: String?, val id: String)

    @Test fun inboxSortPinsUnresolvedRequestedFirst() {
        val rows = listOf(
            InboxRow(false, TeachState.READY, "2026-10-27T21:20:00", "q_newest"),
            InboxRow(true, TeachState.READY, "2026-10-27T21:05:00", "requested_20261027-210500"),
            InboxRow(false, TeachState.READY, "2026-10-27T21:10:00", "q_mid"),
            InboxRow(true, TeachState.READY, "2026-10-27T21:15:00", "requested_20261027-211500"))
        val sorted = TeachLogic.sortInboxRows(
            rows, { it.requested }, { it.state }, { it.at }, { it.id })
        // Both requested rows lead (newest first among themselves),
        // even though q_newest is newer than both; questions follow
        // in the usual newest-first order.
        assertEquals(
            listOf("requested_20261027-211500", "requested_20261027-210500", "q_newest", "q_mid"),
            sorted.map { it.id })
    }

    @Test fun inboxSortReleasesThePinOnceAnswered() {
        val rows = listOf(
            InboxRow(false, TeachState.READY, "2026-10-27T21:10:00", "q_mid"),
            InboxRow(true, TeachState.ANSWERED_PENDING, "2026-10-27T21:05:00", "requested_a"),
            InboxRow(true, TeachState.ANSWER_FAILED, "2026-10-27T21:01:00", "requested_failed"))
        val sorted = TeachLogic.sortInboxRows(
            rows, { it.requested }, { it.state }, { it.at }, { it.id })
        // ANSWERED_PENDING releases the pin (it sorts by time among
        // the rest); ANSWER_FAILED stays pinned — still unresolved,
        // the owner may redraw.
        assertEquals(listOf("requested_failed", "q_mid", "requested_a"), sorted.map { it.id })
        assertTrue(TeachLogic.isPinnedRequested(true, TeachState.READY))
        assertTrue(TeachLogic.isPinnedRequested(true, TeachState.ANSWER_FAILED))
        assertFalse(TeachLogic.isPinnedRequested(true, TeachState.ANSWERED_PENDING))
        assertFalse(TeachLogic.isPinnedRequested(true, TeachState.ANSWER_SENT))
        assertFalse(TeachLogic.isPinnedRequested(false, TeachState.READY))
    }

    // -- Teach on demand: the request state machine (SPEC §14) --------------

    private val t0 = 1_000_000L
    private fun req(id: String = "req-1", at: Long = t0, qid: String? = null) =
        TeachLogic.TeachRequest(id, at, qid)

    private fun status(
        status: String?, questionId: String? = null, reason: String? = null
    ) = TeachContract.TeachRequestStatus("req-1", status, questionId, reason)

    @Test fun requestPhases() {
        assertEquals(TeachLogic.RequestPhase.IDLE, TeachLogic.requestPhase(null, t0))
        assertEquals(TeachLogic.RequestPhase.WAITING_REPLY,
            TeachLogic.requestPhase(req(), t0 + 1_000))
        assertEquals(TeachLogic.RequestPhase.WAITING_ITEM,
            TeachLogic.requestPhase(req(qid = "requested_20261027-210500"), t0 + 1_000))
        // The deadline is 90 s: at exactly 90 s the wait still holds…
        assertEquals(TeachLogic.RequestPhase.WAITING_REPLY,
            TeachLogic.requestPhase(req(), t0 + TeachLogic.REQUEST_TIMEOUT_MS))
        // …one millisecond past it, the request is expired — even
        // with `sent` heard: the item never came.
        assertEquals(TeachLogic.RequestPhase.EXPIRED,
            TeachLogic.requestPhase(req(), t0 + TeachLogic.REQUEST_TIMEOUT_MS + 1))
        assertEquals(TeachLogic.RequestPhase.EXPIRED,
            TeachLogic.requestPhase(
                req(qid = "requested_20261027-210500"),
                t0 + TeachLogic.REQUEST_TIMEOUT_MS + 1))
        assertEquals(90_000L, TeachLogic.REQUEST_TIMEOUT_MS)
    }

    @Test fun requestTapMintsOrReplaysNeverBoth() {
        // Idle: mint with the fresh id and the tap time.
        val mint = TeachLogic.requestTap(null, t0, "new-id") as TeachLogic.TapAction.Mint
        assertEquals(TeachLogic.TeachRequest("new-id", t0, null), mint.request)
        // Waiting: the SAME outstanding request replays — the
        // double-tap lock. The offered new id is discarded.
        val waiting = req()
        val replay = TeachLogic.requestTap(
            waiting, t0 + 5_000, "other-id") as TeachLogic.TapAction.Replay
        assertEquals(waiting, replay.request)
        // Waiting-for-item also locks.
        val replay2 = TeachLogic.requestTap(
            req(qid = "requested_20261027-210500"), t0 + 5_000, "other-id")
        assertTrue(replay2 is TeachLogic.TapAction.Replay)
        // Expired: retired by the tap — a NEW request is minted.
        val remint = TeachLogic.requestTap(
            req(), t0 + TeachLogic.REQUEST_TIMEOUT_MS + 1, "fresh-id")
                as TeachLogic.TapAction.Mint
        assertEquals("fresh-id", remint.request.requestId)
        assertEquals(t0 + TeachLogic.REQUEST_TIMEOUT_MS + 1, remint.request.requestedAtMs)
    }

    @Test fun requestReplayDecision() {
        // Once per run, only while unresolved and unexpired.
        assertTrue(TeachLogic.shouldReplayRequest(req(), t0 + 1_000, replayedThisRun = false))
        assertFalse(TeachLogic.shouldReplayRequest(req(), t0 + 1_000, replayedThisRun = true))
        assertTrue(TeachLogic.shouldReplayRequest(
            req(qid = "requested_20261027-210500"), t0 + 1_000, replayedThisRun = false))
        assertFalse(TeachLogic.shouldReplayRequest(null, t0, replayedThisRun = false))
        assertFalse(TeachLogic.shouldReplayRequest(
            req(), t0 + TeachLogic.REQUEST_TIMEOUT_MS + 1, replayedThisRun = false))
    }

    @Test fun requestOutcomeSent() {
        val sent = TeachLogic.outcomeForRequestStatus(status("sent", "requested_20261027-210500"))
        assertEquals(TeachLogic.RequestOutcome.Sent("requested_20261027-210500"), sent)
        // A `sent` with no usable item id cannot link anything: the
        // wait is unchanged (the item or the deadline resolves it).
        assertEquals(TeachLogic.RequestOutcome.StillWaiting,
            TeachLogic.outcomeForRequestStatus(status("sent")))
        assertEquals(TeachLogic.RequestOutcome.StillWaiting,
            TeachLogic.outcomeForRequestStatus(status("sent", "bad/id")))
    }

    @Test fun requestOutcomeNoPictureAndRateLimited() {
        val noPic = TeachLogic.outcomeForRequestStatus(
            status("no_picture", reason = "No picture right now — the camera has not sent a new frame."))
        assertEquals(TeachLogic.RequestOutcome.NoPicture(
            "No picture right now — the camera has not sent a new frame."), noPic)
        // Missing reason ⇒ the app's own plain default, never silence.
        assertEquals(TeachLogic.RequestOutcome.NoPicture(TeachLogic.REQUEST_NO_PICTURE_DEFAULT),
            TeachLogic.outcomeForRequestStatus(status("no_picture")))
        assertTrue(TeachLogic.REQUEST_NO_PICTURE_DEFAULT.contains("couldn't get a picture"))
        val limited = TeachLogic.outcomeForRequestStatus(
            status("rate_limited", reason = "One picture at a time — give it a few seconds."))
        assertEquals(TeachLogic.RequestOutcome.RateLimited(
            "One picture at a time — give it a few seconds."), limited)
        assertEquals(TeachLogic.RequestOutcome.RateLimited(TeachLogic.REQUEST_RATE_LIMITED_DEFAULT),
            TeachLogic.outcomeForRequestStatus(status("rate_limited")))
    }

    @Test fun requestOutcomeErrorsFollowTheSharedPermanence() {
        val pairing = TeachLogic.outcomeForRequestStatus(status(
            "error", reason = "pairing token not recognised — connect again from Home Assistant"))
        assertTrue(pairing is TeachLogic.RequestOutcome.FailedPermanent)
        // The connect-again words pass through unchanged — they ARE
        // the app's stale-pairing surface.
        assertEquals("pairing token not recognised — connect again from Home Assistant",
            (pairing as TeachLogic.RequestOutcome.FailedPermanent).note)
        assertTrue(TeachLogic.outcomeForRequestStatus(
            status("error", reason = "bad meta: unknown field"))
            is TeachLogic.RequestOutcome.FailedPermanent)
        val transient = TeachLogic.outcomeForRequestStatus(
            status("error", reason = "could not save right now"))
        assertEquals(TeachLogic.RequestOutcome.TransientError("could not save right now"), transient)
        assertEquals(TeachLogic.RequestOutcome.TransientError(TeachLogic.REQUEST_ERROR_DEFAULT),
            TeachLogic.outcomeForRequestStatus(status("error")))
    }

    @Test fun requestOutcomeIgnoresTheUnknown() {
        // Unknown status words and malformed statuses never resolve
        // or kill the wait; the 90 s deadline is the backstop.
        assertEquals(TeachLogic.RequestOutcome.StillWaiting,
            TeachLogic.outcomeForRequestStatus(status("mystery")))
        assertEquals(TeachLogic.RequestOutcome.StillWaiting,
            TeachLogic.outcomeForRequestStatus(status(null)))
        assertEquals(TeachLogic.RequestOutcome.StillWaiting,
            TeachLogic.outcomeForRequestStatus(null))
    }

    @Test fun requestTimeoutNoteIsPlain() {
        assertEquals("The detector didn't send a picture — try again",
            TeachLogic.REQUEST_TIMEOUT_NOTE)
    }

    // -- post-check sweep (v0.4.8) ------------------------------------------

    private fun sweepRow(
        id: String,
        state: String = TeachState.READY,
        requested: Boolean = false,
        withdrawn: Boolean = false,
    ) = TeachLogic.SweepRow(id, state, requested, withdrawn)

    @Test fun sweepDropsWaitingRowsThatNeverArrived() {
        val rows = listOf(
            sweepRow("gone1"),
            sweepRow("gone2", TeachState.AWAITING_META),
            sweepRow("gone3", TeachState.AWAITING_FRAME),
            sweepRow("gone4", TeachState.UNOPENABLE),
            sweepRow("live1"),
        )
        assertEquals(
            listOf("gone1", "gone2", "gone3", "gone4"),
            TeachLogic.sweepCandidates(rows, setOf("live1")))
    }

    @Test fun sweepNeverTouchesAnswersRequestedOrWithdrawn() {
        val rows = listOf(
            sweepRow("a1", TeachState.ANSWERED_PENDING),
            sweepRow("a2", TeachState.ANSWER_SENT),
            sweepRow("a3", TeachState.ANSWER_FAILED),
            sweepRow("r1", TeachState.READY, requested = true),
            sweepRow("w1", TeachState.READY, withdrawn = true),
        )
        assertTrue(TeachLogic.sweepCandidates(rows, emptySet()).isEmpty())
    }

    @Test fun sweepWithEverythingLiveDropsNothing() {
        val rows = listOf(sweepRow("q1"), sweepRow("q2"))
        assertTrue(
            TeachLogic.sweepCandidates(rows, setOf("q1", "q2")).isEmpty())
    }

    @Test fun trackerLiveIdsAndQueueFlag() {
        val t = SyncTracker()
        assertFalse(t.hasQueue())
        assertTrue(t.liveIds().isEmpty())
        t.onQuestion("q1", tombstone = false)
        t.onMeta("q1", tombstone = false)
        t.onMeta("q2", tombstone = false)
        assertEquals(setOf("q1", "q2"), t.liveIds())
        t.onQuestion("q1", tombstone = true)
        assertEquals(setOf("q2"), t.liveIds())
        t.onQueue(7)
        assertTrue(t.hasQueue())
    }
}
