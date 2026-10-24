package com.animaldetector.learning

import android.graphics.Bitmap

/**
 * Shared holder for the newest screen-capture frame (same process:
 * CaptureService writes, ScreenCaptureActivity reads). Frames are JPEG
 * bytes plus when they were taken.
 */
object ScreenFrameHolder {
    @Volatile var jpeg: ByteArray? = null
    @Volatile var takenAtMs: Long = 0L
    @Volatile var sessionActive: Boolean = false
    @Volatile var lastError: String? = null

    fun clear() {
        jpeg = null
        takenAtMs = 0L
        lastError = null
    }
}

/**
 * FLAG_SECURE detection: apps that block screen capture (DRM / secure
 * windows) hand MediaProjection an all-black frame. Sampling a grid of
 * pixels and finding (nearly) all of them near-black means the frame is
 * blocked or the screen is genuinely black — either way it is useless
 * as a training example and must be refused, never saved silently.
 * Pure function on packed ARGB samples so it is JVM-unit-testable.
 */
object BlackFrame {
    /** True when >= [threshold] of [samples] are near-black. */
    fun isAllBlack(samples: IntArray, threshold: Float = 0.99f): Boolean {
        if (samples.isEmpty()) return true
        var black = 0
        for (px in samples) {
            val r = (px shr 16) and 0xFF
            val g = (px shr 8) and 0xFF
            val b = px and 0xFF
            if (r < 8 && g < 8 && b < 8) black++
        }
        return black.toFloat() / samples.size >= threshold
    }

    /** Sample a grid (~32x32) of pixels out of a bitmap. */
    fun sample(bitmap: Bitmap): IntArray {
        val stepX = maxOf(1, bitmap.width / 32)
        val stepY = maxOf(1, bitmap.height / 32)
        val out = ArrayList<Int>(33 * 33)
        var y = 0
        while (y < bitmap.height) {
            var x = 0
            while (x < bitmap.width) {
                out.add(bitmap.getPixel(x, y))
                x += stepX
            }
            y += stepY
        }
        return out.toIntArray()
    }
}
