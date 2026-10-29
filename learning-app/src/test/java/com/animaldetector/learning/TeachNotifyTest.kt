package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The pile-up notification's pure decision rule (v0.4.7). */
class TeachNotifyTest {

    @Test fun postsOnlyAtOrOverTheThreshold() {
        assertFalse(TeachNotify.shouldPost(0, -1))
        assertFalse(TeachNotify.shouldPost(TeachNotify.PILE_UP_THRESHOLD - 1, -1))
        assertTrue(TeachNotify.shouldPost(TeachNotify.PILE_UP_THRESHOLD, -1))
        assertTrue(TeachNotify.shouldPost(192, -1))
    }

    @Test fun repostsOnlyWhenTheCountChanges() {
        assertFalse(TeachNotify.shouldPost(40, 40))
        assertTrue(TeachNotify.shouldPost(41, 40))
        assertTrue(TeachNotify.shouldPost(25, 40))
    }

    @Test fun clearsWhenThePileIsWorkedDown() {
        assertTrue(TeachNotify.shouldClear(3, 40))
        assertTrue(TeachNotify.shouldClear(0, 10))
        assertFalse(TeachNotify.shouldClear(10, 40))
        assertFalse(TeachNotify.shouldClear(3, -1))
    }

    @Test fun notificationTextCarriesTheCount() {
        assertEquals("12 teach questions are waiting",
            TeachNotify.notificationText(12))
    }
}
