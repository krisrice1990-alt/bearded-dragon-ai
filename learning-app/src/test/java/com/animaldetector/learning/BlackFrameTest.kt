package com.animaldetector.learning

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BlackFrameTest {
    private fun px(r: Int, g: Int, b: Int): Int =
        (0xFF shl 24) or (r shl 16) or (g shl 8) or b

    @Test fun allBlackIsDetected() {
        val samples = IntArray(1024) { px(0, 0, 0) }
        assertTrue(BlackFrame.isAllBlack(samples))
    }

    @Test fun nearBlackNoiseStillCountsAsBlocked() {
        val samples = IntArray(100) { px(3, 2, 5) }
        assertTrue(BlackFrame.isAllBlack(samples))
    }

    @Test fun aRealFrameIsNotBlack() {
        val samples = IntArray(100) { i -> if (i % 3 == 0) px(120, 90, 40) else px(30, 30, 30) }
        assertFalse(BlackFrame.isAllBlack(samples))
    }

    @Test fun mostlyBlackWithBrightUiIsNotRefused() {
        // A dark scene with a bright overlay/UI element: 90% black is
        // below the 99% refusal threshold, so the frame is kept.
        val samples = IntArray(100) { i -> if (i < 10) px(255, 255, 255) else px(0, 0, 0) }
        assertFalse(BlackFrame.isAllBlack(samples))
    }

    @Test fun emptySamplesAreTreatedAsBlocked() {
        assertTrue(BlackFrame.isAllBlack(IntArray(0)))
    }
}
