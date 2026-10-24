package com.animaldetector.learning

/**
 * Pure logic for the "ask if it's him" flow (v0.1.8): the detector in
 * Home Assistant reads the camera; when a frame is captured the app
 * takes that verdict and ASKS the user to confirm it, instead of
 * silently trusting or ignoring it. JVM-unit-testable.
 */
object AskLogic {

    /** The label a presence verdict corresponds to. */
    fun predictionLabel(present: Boolean): String =
        if (present) Labels.BEARDED_DRAGON else Labels.NO_DRAGON

    /** Dialog title for the verdict. */
    fun questionTitle(present: Boolean): String =
        if (present) "Is this him?" else "Is he really not in this one?"

    /** What the detector says, in plain words. */
    fun verdictText(present: Boolean, confidence: Float?): String {
        val sure = confidence?.let { " · ${Math.round(it * 100)}% sure" } ?: ""
        return if (present) "The detector says: this IS the dragon$sure."
        else "The detector says: no dragon in this one$sure."
    }

    /** The question is only worth asking when there IS a verdict and the
     *  record hasn't been answered yet. */
    fun shouldAsk(aiPrediction: String?, verification: String): Boolean =
        aiPrediction != null && verification == Labels.UNCONFIRMED
}
