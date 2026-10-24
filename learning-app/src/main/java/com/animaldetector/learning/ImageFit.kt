package com.animaldetector.learning

/**
 * Pure display-fit math for the label screen (JVM-unit-testable).
 * The drawing canvas used to be a fixed 320dp-tall strip: fine for a
 * wide camera frame, but a portrait phone screenshot (screen captures
 * are ~9:19) shrank to a small letterboxed picture that was hard to
 * outline. The canvas now sizes itself to the photo's aspect ratio.
 */
object ImageFit {
    /** Height (px) for a canvas [viewWidthPx] wide showing a bmpW x bmpH
     *  image fit-center, clamped to [minPx]..[maxPx]. */
    fun canvasHeightPx(viewWidthPx: Int, bmpW: Int, bmpH: Int, minPx: Int, maxPx: Int): Int {
        if (bmpW <= 0 || bmpH <= 0 || viewWidthPx <= 0) return minPx
        val h = (viewWidthPx.toDouble() * bmpH.toDouble() / bmpW.toDouble()).toInt()
        return h.coerceIn(minPx, maxPx)
    }
}
