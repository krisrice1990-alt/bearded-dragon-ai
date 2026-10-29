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

    // -- "What the AI is looking for" (v0.4.7) -------------------------
    //
    // HONESTY FENCE, same discipline as the counts above: the phone
    // can only say what the detector told it. Teach questions are
    // always about the dragon — that much the contract guarantees.
    // The running model's full class list + identity arrive only if
    // a queue message carries the optional model/classes fields
    // (TeachContract.parseQueue); no add-on sends them yet, so the
    // usual text is the "isn't told" one, and the day an add-on
    // starts sending them this text names every class — that is
    // how the owner sees a new model (rock, stick) really landed.

    /** A model class name in the words the panel uses, with the
     *  dragon personalised to the pet's name. */
    fun classDisplayName(className: String, petDisplay: String): String = when (className) {
        "bearded_dragon" -> "$petDisplay (bearded dragon)"
        "heating_lamp" -> "the heating lamp"
        else -> className.replace('_', ' ').replaceFirstChar { it.uppercase() }
    }

    fun lookingForText(queue: TeachContract.TeachQueue?, petDisplay: String): String {
        val classes = queue?.classes ?: emptyList()
        if (classes.isEmpty()) {
            return "Teach questions on this phone are always about $petDisplay.\n" +
                "The detector doesn't tell the phone which model it's " +
                "running or everything it can recognise — the detector's " +
                "own panel shows that under AI status."
        }
        return buildString {
            queue?.modelName?.let { append("Running model: $it\n") }
            append("It can recognise:")
            for (c in classes) append("\n• ${classDisplayName(c, petDisplay)}")
        }
    }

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
