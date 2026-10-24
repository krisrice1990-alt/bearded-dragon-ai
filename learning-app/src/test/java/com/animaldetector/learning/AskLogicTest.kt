package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AskLogicTest {
    @Test fun verdictMapsToLabels() {
        assertEquals(Labels.BEARDED_DRAGON, AskLogic.predictionLabel(true))
        assertEquals(Labels.NO_DRAGON, AskLogic.predictionLabel(false))
    }

    @Test fun wordingIncludesRoundedConfidence() {
        assertTrue(AskLogic.verdictText(true, 0.87f).contains("87% sure"))
        assertTrue(AskLogic.verdictText(true, 0.87f).contains("IS the dragon"))
        assertTrue(AskLogic.verdictText(false, null).contains("no dragon"))
        assertFalse(AskLogic.verdictText(false, null).contains("%"))
    }

    @Test fun questionsDifferByVerdict() {
        assertEquals("Is this him?", AskLogic.questionTitle(true))
        assertTrue(AskLogic.questionTitle(false).contains("not in this one"))
    }

    @Test fun askOnlyWhenVerdictExistsAndUnanswered() {
        assertTrue(AskLogic.shouldAsk(Labels.BEARDED_DRAGON, Labels.UNCONFIRMED))
        assertFalse(AskLogic.shouldAsk(null, Labels.UNCONFIRMED))
        assertFalse(AskLogic.shouldAsk(Labels.BEARDED_DRAGON, Labels.CONFIRMED))
        assertFalse(AskLogic.shouldAsk(Labels.NO_DRAGON, Labels.CORRECTED))
    }
}
