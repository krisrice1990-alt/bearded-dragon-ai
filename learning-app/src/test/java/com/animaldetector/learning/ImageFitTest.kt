package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Test

class ImageFitTest {
    @Test fun wideCameraFrameUsesWidthDrivenHeight() {
        // 1920x1080 frame on a 1000px-wide canvas -> 562px tall.
        assertEquals(562, ImageFit.canvasHeightPx(1000, 1920, 1080, 200, 2000))
    }

    @Test fun portraitScreenshotIsClampedToMax() {
        // 1080x2400 portrait would need 2222px tall; clamped to max.
        assertEquals(620, ImageFit.canvasHeightPx(1000, 1080, 2400, 280, 620))
    }

    @Test fun veryWideShortFrameIsClampedToMin() {
        assertEquals(280, ImageFit.canvasHeightPx(1000, 4000, 400, 280, 620))
    }

    @Test fun badBitmapFallsBackToMin() {
        assertEquals(280, ImageFit.canvasHeightPx(1000, 0, 0, 280, 620))
    }
}
