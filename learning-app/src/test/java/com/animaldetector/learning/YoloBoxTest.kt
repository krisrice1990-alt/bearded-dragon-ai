package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class YoloBoxTest {
    @Test fun validBox() {
        assertTrue(YoloBox(0.1f, 0.2f, 0.3f, 0.4f).isValid())
        assertTrue(YoloBox(0f, 0f, 1f, 1f).isValid())
    }

    @Test fun invalidBoxes() {
        assertFalse(YoloBox(-0.1f, 0f, 0.5f, 0.5f).isValid())
        assertFalse(YoloBox(0f, 0f, 0f, 0.5f).isValid())       // zero width
        assertFalse(YoloBox(0.9f, 0f, 0.2f, 0.5f).isValid())   // x+w > 1
        assertFalse(YoloBox(0f, 1.1f, 0.5f, 0.5f).isValid())
    }

    @Test fun toYoloLineIsCenterForm() {
        // top-left (0.1,0.2) size 0.4x0.6 -> center (0.3,0.5)
        assertEquals("0 0.300000 0.500000 0.400000 0.600000", YoloBox(0.1f, 0.2f, 0.4f, 0.6f).toYoloLine())
    }

    @Test fun fromCornersNormalisesAndClamps() {
        val b = YoloBox.fromCorners(0.8f, 0.9f, 0.2f, 0.3f) // reversed corners
        assertEquals(0.2f, b.x, 1e-6f); assertEquals(0.3f, b.y, 1e-6f)
        assertEquals(0.6f, b.w, 1e-6f); assertEquals(0.6f, b.h, 1e-6f)
        val c = YoloBox.fromCorners(-0.5f, -0.5f, 1.5f, 1.5f)
        assertEquals(YoloBox(0f, 0f, 1f, 1f), c)
    }

    @Test fun yoloRoundTrip() {
        val original = YoloBox(0.25f, 0.25f, 0.5f, 0.5f)
        val parsed = YoloBox.fromYoloLine(original.toYoloLine())
        assertEquals(0, parsed!!.first)
        assertEquals(original.x, parsed.second.x, 1e-5f)
        assertEquals(original.w, parsed.second.w, 1e-5f)
    }

    @Test fun fromYoloLineRejectsGarbage() {
        assertNull(YoloBox.fromYoloLine("hello"))
        assertNull(YoloBox.fromYoloLine("0 0.5 0.5 -1 0.5"))
        assertNull(YoloBox.fromYoloLine("x 0.5 0.5 0.5 0.5"))
    }

    @Test fun relativeToRegionRebasesBox() {
        val region = YoloBox(0.5f, 0.0f, 0.5f, 1.0f)
        val rel = YoloBox(0.6f, 0.25f, 0.2f, 0.5f).relativeTo(region)
        assertTrue(rel != null)
        assertEquals(0.2f, rel!!.x, 0.001f)
        assertEquals(0.25f, rel.y, 0.001f)
        assertEquals(0.4f, rel.w, 0.001f)
        assertEquals(0.5f, rel.h, 0.001f)
    }

    @Test fun relativeToRegionClampsPartialOverlap() {
        val region = YoloBox(0.5f, 0.0f, 0.5f, 1.0f)
        val rel = YoloBox(0.4f, 0.0f, 0.2f, 1.0f).relativeTo(region)
        assertTrue(rel != null)
        assertEquals(0.0f, rel!!.x, 0.001f)
        assertEquals(0.2f, rel.w, 0.001f)
    }

    @Test fun relativeToRegionNullWhenOutside() {
        val region = YoloBox(0.5f, 0.0f, 0.5f, 1.0f)
        assertNull(YoloBox(0.0f, 0.0f, 0.4f, 1.0f).relativeTo(region))
        assertNull(YoloBox(0.5f, 0.0f, 0.5f, 1.0f).relativeTo(YoloBox(0f, 0f, 0f, 0f)))
    }
}
