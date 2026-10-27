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
}
