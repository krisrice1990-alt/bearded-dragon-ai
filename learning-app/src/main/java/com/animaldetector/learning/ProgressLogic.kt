package com.animaldetector.learning

/**
 * Progress page counts (REDESIGN-DESIGN.md §B.6), as pure functions
 * so they are JVM-unit-testable like every other rule in this app.
 *
 * HONESTY FENCE: these are LIVE counts over the rows the phone still
 * holds — there is no lifetime total anywhere in this app. Filed
 * lesson rows age out of the queue ~7 days after the detector's ack
 * (QueueLogic.isAgedOutAcked) and teach answers leave no trace once
 * acked, so nothing here may be presented as an all-time total; the
 * Progress screen carries the caption that says exactly that.
 */
object ProgressLogic {

    data class LessonCounts(
        /** Rows still in `pending` — waiting to send. */
        val waiting: Int,
        /** Rows sent, awaiting the detector's filing ack. */
        val sent: Int,
        /** Rows the detector confirmed filed (retained ~7 days only). */
        val filed: Int,
        /** Rows the detector refused permanently, reason on the row. */
        val failed: Int
    )

    data class TeachCounts(
        /** Questions waiting for the user's answer (Home's teach chip). */
        val waiting: Int,
        /** Answers composed/published, awaiting the add-on's ack. */
        val onTheirWay: Int,
        /** Answers the add-on refused permanently. */
        val failed: Int
    )

    fun lessonCounts(rows: List<Example>): LessonCounts = LessonCounts(
        waiting = rows.count { it.syncState == Example.SYNC_PENDING },
        sent = rows.count { it.syncState == Example.SYNC_SENT },
        filed = rows.count { it.syncState == Example.SYNC_ACKED },
        failed = rows.count { it.syncState == Example.SYNC_FAILED }
    )

    /** Withdrawn questions (answered in Home Assistant, replaced or
     *  pruned by the add-on) never count — the list screen hides them
     *  for the same reason. */
    fun teachCounts(rows: List<TeachQuestion>): TeachCounts {
        val live = rows.filter { !it.withdrawn }
        return TeachCounts(
            waiting = live.count { it.state == TeachState.READY },
            onTheirWay = live.count {
                it.state == TeachState.ANSWERED_PENDING ||
                    it.state == TeachState.ANSWER_SENT
            },
            failed = live.count { it.state == TeachState.ANSWER_FAILED }
        )
    }
}
