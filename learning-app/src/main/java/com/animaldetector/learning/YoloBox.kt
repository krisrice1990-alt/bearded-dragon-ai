package com.animaldetector.learning

import java.util.Locale
import kotlin.math.max
import kotlin.math.min

/**
 * Normalised bounding box in TOP-LEFT + size form (the contract form):
 * x, y = top-left corner, w, h = size, all in 0..1 relative to the image.
 * Pure Kotlin (no Android imports) so it is JVM-unit-testable.
 */
data class YoloBox(val x: Float, val y: Float, val w: Float, val h: Float) {

    fun isValid(): Boolean =
        x in 0f..1f && y in 0f..1f && w > 0f && h > 0f &&
            w <= 1f && h <= 1f && x + w <= 1.0001f && y + h <= 1.0001f

    /** YOLO label line for class 0 (bearded_dragon): "0 cx cy w h". */
    fun toYoloLine(classId: Int = 0): String {
        val cx = x + w / 2f
        val cy = y + h / 2f
        return String.format(Locale.US, "%d %.6f %.6f %.6f %.6f", classId, cx, cy, w, h)
    }

    /**
     * This box re-expressed relative to [region] (e.g. the enclosure
     * border), as if the image were cropped to the region — used when
     * the dataset export crops a photo to the enclosure. The overlap is
     * clamped to the region; null when the box doesn't overlap it at all.
     */
    fun relativeTo(region: YoloBox): YoloBox? {
        if (region.w <= 0f || region.h <= 0f) return null
        val nx1 = max(x, region.x)
        val ny1 = max(y, region.y)
        val nx2 = min(x + w, region.x + region.w)
        val ny2 = min(y + h, region.y + region.h)
        if (nx2 <= nx1 || ny2 <= ny1) return null
        return YoloBox(
            (nx1 - region.x) / region.w,
            (ny1 - region.y) / region.h,
            (nx2 - nx1) / region.w,
            (ny2 - ny1) / region.h
        )
    }

    companion object {
        /** Build from corner form (x1,y1)-(x2,y2), normalising order and clamping to 0..1. */
        fun fromCorners(x1: Float, y1: Float, x2: Float, y2: Float): YoloBox {
            val lx = min(x1, x2).coerceIn(0f, 1f)
            val rx = max(x1, x2).coerceIn(0f, 1f)
            val ty = min(y1, y2).coerceIn(0f, 1f)
            val by = max(y1, y2).coerceIn(0f, 1f)
            return YoloBox(lx, ty, rx - lx, by - ty)
        }

        /** Parse a YOLO label line ("class cx cy w h") back to top-left form. Null if malformed. */
        fun fromYoloLine(line: String): Pair<Int, YoloBox>? {
            val p = line.trim().split(Regex("\\s+"))
            if (p.size != 5) return null
            val cid = p[0].toIntOrNull() ?: return null
            val cx = p[1].toFloatOrNull() ?: return null
            val cy = p[2].toFloatOrNull() ?: return null
            val w = p[3].toFloatOrNull() ?: return null
            val h = p[4].toFloatOrNull() ?: return null
            if (w <= 0f || h <= 0f) return null
            val box = YoloBox(
                (cx - w / 2f).coerceIn(0f, 1f), (cy - h / 2f).coerceIn(0f, 1f),
                w.coerceIn(0f, 1f), h.coerceIn(0f, 1f)
            )
            return cid to box
        }
    }
}
