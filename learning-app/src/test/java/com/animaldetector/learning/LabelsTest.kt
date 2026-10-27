package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LabelsTest {
    @Test fun slugMatchesContract() {
        assertEquals("camera_terrarium", nodeSlug("camera.terrarium"))
        assertEquals("camera_terrarium", nodeSlug("Camera.Terrarium"))
        assertEquals("camera_front_door_2", nodeSlug("camera.front-door 2"))
        assertEquals("camera_x", nodeSlug(".camera..x."))
    }

    @Test fun yoloMapping() {
        assertEquals(0, Labels.yoloClassId(Labels.BEARDED_DRAGON))
        assertNull(Labels.yoloClassId(Labels.NO_DRAGON)) // empty label file
    }

    @Test(expected = IllegalArgumentException::class)
    fun behaviourTagIsNeverAYoloClass() {
        Labels.yoloClassId("basking")
    }

    @Test fun verificationGate() {
        assertTrue(Labels.isVerified(Labels.CONFIRMED))
        assertTrue(Labels.isVerified(Labels.CORRECTED))
        assertFalse(Labels.isVerified(Labels.UNCONFIRMED))
    }

    @Test fun behaviourVocabulary() {
        assertEquals(
            listOf("basking", "in_hide", "moving", "eating", "drinking", "digging", "other", "uncertain"),
            Labels.BEHAVIOUR_TAGS
        )
        assertTrue(Labels.isValidBehaviourTag(null))
        assertTrue(Labels.isValidBehaviourTag("in_hide"))
        assertFalse(Labels.isValidBehaviourTag("sleeping"))
    }

    // v2: the Exporter is deleted with the export feature, so its filter
    // test went with it. The send queue's verified-only gate is pinned
    // by QueueLogicTest.sendableNeedsConfirmedBox instead.
}
