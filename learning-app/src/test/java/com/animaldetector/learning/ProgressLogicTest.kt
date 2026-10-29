package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ProgressLogicTest {
    private fun lesson(syncState: String) = Example(
        id = "evt-$syncState-${counter++}",
        capturedAt = "2026-10-27T06:00:00Z",
        confirmedLabel = Labels.BEARDED_DRAGON,
        box = YoloBox(0.1f, 0.2f, 0.3f, 0.4f),
        cameraId = ContractV2.CAMERA_ID,
        verification = Labels.CONFIRMED,
        syncState = syncState
    )

    private var counter = 0

    private fun question(state: String, withdrawn: Boolean = false) = TeachQuestion(
        questionId = "q-$state-$withdrawn-${counter++}",
        state = state,
        withdrawn = withdrawn
    )

    @Test fun lessonCountsSplitBySyncState() {
        val rows = listOf(
            lesson(Example.SYNC_PENDING), lesson(Example.SYNC_PENDING),
            lesson(Example.SYNC_SENT),
            lesson(Example.SYNC_ACKED), lesson(Example.SYNC_ACKED),
            lesson(Example.SYNC_ACKED),
            lesson(Example.SYNC_FAILED)
        )
        val counts = ProgressLogic.lessonCounts(rows)
        assertEquals(2, counts.waiting)
        assertEquals(1, counts.sent)
        assertEquals(3, counts.filed)
        assertEquals(1, counts.failed)
    }

    @Test fun lessonCountsOfEmptyQueueAreZero() {
        val counts = ProgressLogic.lessonCounts(emptyList())
        assertEquals(0, counts.waiting)
        assertEquals(0, counts.sent)
        assertEquals(0, counts.filed)
        assertEquals(0, counts.failed)
    }

    @Test fun teachCountsGroupAnswersOnTheirWay() {
        val rows = listOf(
            question(TeachState.READY), question(TeachState.READY),
            question(TeachState.ANSWERED_PENDING),
            question(TeachState.ANSWER_SENT),
            question(TeachState.ANSWER_FAILED)
        )
        val counts = ProgressLogic.teachCounts(rows)
        assertEquals(2, counts.waiting)
        assertEquals(2, counts.onTheirWay)
        assertEquals(1, counts.failed)
    }

    @Test fun teachCountsIgnoreWithdrawnAndUnreadyRows() {
        val rows = listOf(
            question(TeachState.READY, withdrawn = true),
            question(TeachState.ANSWER_FAILED, withdrawn = true),
            question(TeachState.AWAITING_META),
            question(TeachState.UNOPENABLE)
        )
        val counts = ProgressLogic.teachCounts(rows)
        assertEquals(0, counts.waiting)
        assertEquals(0, counts.onTheirWay)
        assertEquals(0, counts.failed)
    }

    // -- "What the AI is looking for" (v0.4.7) --------------------------

    @Test fun lookingForWithoutModelNewsSaysNotTold() {
        val text = ProgressLogic.lookingForText(null, "Spike")
        assertTrue(text.contains("always about Spike"))
        assertTrue(text.contains("doesn't tell the phone"))
        val bare = ProgressLogic.lookingForText(
            TeachContract.TeachQueue(4, 4), "Spike")
        assertEquals(text, bare)
    }

    @Test fun lookingForWithModelNewsNamesEveryClass() {
        val queue = TeachContract.TeachQueue(
            4, 4, modelName = "spike-local-v2",
            classes = listOf("bearded_dragon", "heating_lamp", "rock", "cinder_block"))
        val text = ProgressLogic.lookingForText(queue, "Spike")
        assertTrue(text.contains("Running model: spike-local-v2"))
        assertTrue(text.contains("Spike (bearded dragon)"))
        assertTrue(text.contains("the heating lamp"))
        assertTrue(text.contains("Rock"))
        assertTrue(text.contains("Cinder block"))
    }

    @Test fun classDisplayNames() {
        assertEquals("Spike (bearded dragon)",
            ProgressLogic.classDisplayName("bearded_dragon", "Spike"))
        assertEquals("the heating lamp",
            ProgressLogic.classDisplayName("heating_lamp", "Spike"))
        assertEquals("Stick", ProgressLogic.classDisplayName("stick", "Spike"))
    }
}
