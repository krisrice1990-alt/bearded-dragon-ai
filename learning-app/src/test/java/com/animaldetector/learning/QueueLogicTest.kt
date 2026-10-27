package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Queue state machine + send sizing (DESIGN.md §1, §5 phone tests). */
class QueueLogicTest {
    private fun row(
        syncState: String = Example.SYNC_PENDING,
        verification: String = Labels.CONFIRMED,
        box: YoloBox? = YoloBox(0.1f, 0.2f, 0.3f, 0.4f),
        cameraId: String = ContractV2.CAMERA_ID,
        capturedAt: String = "2026-10-27T06:00:00Z"
    ) = Example(
        id = "evt-1",
        capturedAt = capturedAt,
        confirmedLabel = Labels.BEARDED_DRAGON,
        box = box,
        cameraId = cameraId,
        verification = verification,
        syncState = syncState
    )

    @Test fun sendableNeedsConfirmedBox() {
        assertTrue(QueueLogic.sendable(row()))
        assertTrue(QueueLogic.sendable(row(verification = Labels.CORRECTED)))
        assertFalse(QueueLogic.sendable(row(verification = Labels.UNCONFIRMED)))
        assertFalse(QueueLogic.sendable(row(box = null)))
        assertFalse(QueueLogic.sendable(row(box = YoloBox(0.9f, 0.9f, 0.5f, 0.5f)))) // invalid
        assertFalse(QueueLogic.sendable(row(syncState = Example.SYNC_ACKED)))
        assertFalse(QueueLogic.sendable(row(syncState = Example.SYNC_FAILED)))
        // The legacy-migration shape: a v0.1.x verified boxed row still sends.
        assertTrue(QueueLogic.sendable(row(cameraId = "camera.terrarium")))
        // A sent-unconfirmed row retries (same event_id) on the next run.
        assertTrue(QueueLogic.sendable(row(syncState = Example.SYNC_SENT)))
    }

    @Test fun noAckStaysSentUnconfirmed() {
        val attempted = QueueLogic.beginAttempt(row())
        assertEquals(Example.SYNC_SENT, attempted.syncState)
        assertEquals(1, attempted.syncAttempts)
        val after = QueueLogic.applyOutcome(attempted, QueueLogic.outcomeFor(null))
        assertEquals(Example.SYNC_SENT, after.syncState)
        assertEquals("sent — waiting for the detector to confirm",
            QueueLogic.stateLabel(after))
    }

    @Test fun filedAckSettles() {
        val ack = ContractV2.parseAck("{\"status\":\"filed\"}")
        val after = QueueLogic.applyOutcome(row(), QueueLogic.outcomeFor(ack))
        assertEquals(Example.SYNC_ACKED, after.syncState)
        assertEquals(null, after.lastError)
        assertEquals("sent ✓", QueueLogic.stateLabel(after))
    }

    @Test fun duplicateAckSettles() {
        // Retry after a lost ack: the add-on already filed it, so a
        // duplicate ack settles the row exactly like filed.
        val ack = ContractV2.parseAck("{\"status\":\"duplicate\"}")
        val outcome = QueueLogic.outcomeFor(ack)
        assertEquals(QueueLogic.Outcome.Settled, outcome)
        assertEquals(Example.SYNC_ACKED,
            QueueLogic.applyOutcome(row(), outcome).syncState)
    }

    @Test fun permanentErrorFailsWithReason() {
        val ack = ContractV2.parseAck("{\"status\":\"error\",\"reason\":\"bad token\"}")
        val outcome = QueueLogic.outcomeFor(ack)
        assertTrue(outcome is QueueLogic.Outcome.Failed)
        val after = QueueLogic.applyOutcome(row(), outcome)
        assertEquals(Example.SYNC_FAILED, after.syncState)
        assertTrue(QueueLogic.stateLabel(after).contains("bad token"))
        // Pairing rotation reason is permanent too ("connect again").
        assertTrue(QueueLogic.isPermanentReason("pairing changed — connect again from Home Assistant"))
        assertTrue(QueueLogic.isPermanentReason("oversize frame"))
        assertTrue(QueueLogic.isPermanentReason("bad box: w out of range"))
    }

    @Test fun transientErrorStaysUnconfirmed() {
        val ack = ContractV2.parseAck("{\"status\":\"error\",\"reason\":\"storage busy\"}")
        assertEquals(QueueLogic.Outcome.Unconfirmed, QueueLogic.outcomeFor(ack))
        assertFalse(QueueLogic.isPermanentReason("storage busy"))
        assertFalse(QueueLogic.isPermanentReason(null))
    }

    @Test fun sizingRules() {
        assertEquals(1000 to 500, SendSizing.targetSize(1000, 500)) // already fits
        assertEquals(1920 to 960, SendSizing.targetSize(3840, 1920))
        assertEquals(960 to 1920, SendSizing.targetSize(1920, 3840))
        assertTrue(SendSizing.fits(700_000))
        assertTrue(SendSizing.fits(1_000_000))
        assertFalse(SendSizing.fits(1_000_001))
        assertEquals(listOf(80, 60, 45, 30), SendSizing.QUALITY_LADDER)
    }

    @Test fun ackedRowsAgeOutAfterAWeek() {
        val old = row(syncState = Example.SYNC_ACKED, capturedAt = "2026-10-01T06:00:00Z")
        val nowMs = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", java.util.Locale.US)
            .apply { timeZone = java.util.TimeZone.getTimeZone("UTC") }
            .parse("2026-10-27T06:00:00Z")!!.time
        assertTrue(QueueLogic.isAgedOutAcked(old, nowMs))
        assertFalse(QueueLogic.isAgedOutAcked(row(syncState = Example.SYNC_ACKED), nowMs))
        assertFalse(QueueLogic.isAgedOutAcked(row(), nowMs)) // not acked
    }
}
