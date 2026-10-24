package com.animaldetector.learning

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/**
 * Touch box editor, adapted from the (shelved, now superseded) label-app's
 * proven DrawingView. The bitmap is drawn fit-center (letterboxed); the box
 * lives in normalized 0..1 top-left+size coordinates (YoloBox), so display
 * size never affects the label.
 *
 * Gestures: drag on empty space draws the box; drag inside moves it;
 * drag a corner handle resizes; tap empty space clears selection.
 * This app keeps ONE box (the dragon); drawing again replaces it.
 */
class DrawingView(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {

    var bitmap: Bitmap? = null
        set(value) { field = value; invalidate() }
    /** The dragon outline (green). */
    var box: YoloBox? = null
        set(value) { field = value; invalidate() }
    /** The enclosure border (blue) — the region exports crop to. */
    var border: YoloBox? = null
        set(value) { field = value; invalidate() }
    /** false = gestures edit the dragon outline; true = the enclosure border. */
    var editBorder: Boolean = false
        set(value) { field = value; selected = false; invalidate() }
    var onBoxChanged: (() -> Unit)? = null

    private fun activeBox(): YoloBox? = if (editBorder) border else box
    private fun setActiveBox(b: YoloBox?) {
        if (editBorder) border = b else box = b
    }

    private val density = resources.displayMetrics.density
    private fun dp(v: Float) = v * density

    private val boxPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE; color = Color.rgb(76, 175, 80); strokeWidth = dp(3f)
    }
    private val rubberPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE; color = Color.YELLOW; strokeWidth = dp(2f)
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE; color = Color.rgb(66, 165, 245); strokeWidth = dp(3f)
        pathEffect = android.graphics.DashPathEffect(floatArrayOf(dp(10f), dp(6f)), 0f)
    }
    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL; color = Color.WHITE }

    private enum class Mode { NONE, DRAW, MOVE, RESIZE }
    private var mode = Mode.NONE
    private var dragStartNX = 0f; private var dragStartNY = 0f
    private var lastNX = 0f; private var lastNY = 0f
    private var resizeCorner = -1
    private var rubber: YoloBox? = null
    private var downX = 0f; private var downY = 0f
    private var moved = false
    private var selected = false

    private fun scale(): Float {
        val b = bitmap ?: return 1f
        if (b.width == 0 || b.height == 0 || width == 0 || height == 0) return 1f
        return min(width.toFloat() / b.width, height.toFloat() / b.height)
    }
    private fun offX(): Float { val b = bitmap ?: return 0f; return (width - b.width * scale()) / 2f }
    private fun offY(): Float { val b = bitmap ?: return 0f; return (height - b.height * scale()) / 2f }
    private fun toNormX(px: Float) = ((px - offX()) / scale() / (bitmap?.width ?: 1)).coerceIn(0f, 1f)
    private fun toNormY(py: Float) = ((py - offY()) / scale() / (bitmap?.height ?: 1)).coerceIn(0f, 1f)
    private fun toPxX(nx: Float) = offX() + nx * (bitmap?.width ?: 0) * scale()
    private fun toPxY(ny: Float) = offY() + ny * (bitmap?.height ?: 0) * scale()

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        canvas.drawColor(Color.BLACK)
        val b = bitmap ?: return
        canvas.drawBitmap(b, null, android.graphics.RectF(offX(), offY(), toPxX(1f), toPxY(1f)), null)
        border?.let { drawBox(canvas, it, borderPaint) }
        box?.let { drawBox(canvas, it, boxPaint) }
        rubber?.let { drawBox(canvas, it, rubberPaint) }
        if (selected) activeBox()?.let { bx ->
            for ((cx, cy) in corners(bx)) canvas.drawCircle(toPxX(cx), toPxY(cy), dp(9f), fillPaint)
        }
    }

    private fun corners(b: YoloBox): List<Pair<Float, Float>> =
        listOf(b.x to b.y, (b.x + b.w) to b.y, (b.x + b.w) to (b.y + b.h), b.x to (b.y + b.h))

    private fun drawBox(canvas: Canvas, b: YoloBox, paint: Paint) {
        canvas.drawRect(toPxX(b.x), toPxY(b.y), toPxX(b.x + b.w), toPxY(b.y + b.h), paint)
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (bitmap == null) return false
        // This view lives inside a ScrollView: claim the gesture stream
        // for ourselves, or the page scroll steals every vertical drag
        // and box-drawing is impossible (found on real use, v0.1.3).
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN ->
                parent?.requestDisallowInterceptTouchEvent(true)
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL ->
                parent?.requestDisallowInterceptTouchEvent(false)
        }
        val nx = toNormX(event.x); val ny = toNormY(event.y)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                downX = event.x; downY = event.y; moved = false
                dragStartNX = nx; dragStartNY = ny; lastNX = nx; lastNY = ny
                val cur = activeBox()
                if (selected && cur != null) {
                    val hit = cornerHit(event.x, event.y, cur)
                    if (hit >= 0) { mode = Mode.RESIZE; resizeCorner = hit; return true }
                }
                if (cur != null && nx in cur.x..(cur.x + cur.w) && ny in cur.y..(cur.y + cur.h)) {
                    selected = true; mode = Mode.MOVE; invalidate(); return true
                }
                mode = Mode.DRAW
                rubber = YoloBox(nx, ny, 0f, 0f)
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (abs(event.x - downX) > dp(4f) || abs(event.y - downY) > dp(4f)) moved = true
                when (mode) {
                    Mode.DRAW -> rubber = YoloBox.fromCorners(dragStartNX, dragStartNY, nx, ny)
                    Mode.MOVE -> activeBox()?.let { b ->
                        val dx = (nx - lastNX).coerceIn(-b.x, 1f - (b.x + b.w))
                        val dy = (ny - lastNY).coerceIn(-b.y, 1f - (b.y + b.h))
                        setActiveBox(YoloBox(b.x + dx, b.y + dy, b.w, b.h))
                    }
                    Mode.RESIZE -> activeBox()?.let { setActiveBox(resizeTo(it, nx, ny)) }
                    Mode.NONE -> Unit
                }
                lastNX = nx; lastNY = ny
                invalidate(); return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                when (mode) {
                    Mode.DRAW -> {
                        val r = rubber
                        if (r != null && r.w > 0.01f && r.h > 0.01f) {
                            setActiveBox(r); selected = true; onBoxChanged?.invoke()
                        } else if (!moved) selected = false
                        rubber = null
                    }
                    Mode.MOVE, Mode.RESIZE -> onBoxChanged?.invoke()
                    Mode.NONE -> Unit
                }
                mode = Mode.NONE; resizeCorner = -1
                invalidate(); return true
            }
        }
        return true
    }

    private fun cornerHit(px: Float, py: Float, b: YoloBox): Int {
        val threshold = dp(28f)
        corners(b).forEachIndexed { i, (cx, cy) ->
            val dx = px - toPxX(cx); val dy = py - toPxY(cy)
            if (dx * dx + dy * dy <= threshold * threshold) return i
        }
        return -1
    }

    private fun resizeTo(b: YoloBox, nx: Float, ny: Float): YoloBox {
        val minSize = 0.01f
        val x2 = b.x + b.w; val y2 = b.y + b.h
        return when (resizeCorner) {
            0 -> YoloBox.fromCorners(min(nx, x2 - minSize), min(ny, y2 - minSize), x2, y2)
            1 -> YoloBox.fromCorners(b.x, min(ny, y2 - minSize), max(nx, b.x + minSize), y2)
            2 -> YoloBox.fromCorners(b.x, b.y, max(nx, b.x + minSize), max(ny, b.y + minSize))
            else -> YoloBox.fromCorners(min(nx, x2 - minSize), b.y, x2, max(ny, b.y + minSize))
        }
    }
}
