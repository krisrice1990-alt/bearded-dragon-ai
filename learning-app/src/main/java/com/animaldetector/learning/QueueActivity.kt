package com.animaldetector.learning

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.view.ViewGroup
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File

/**
 * Waiting / Sent (DESIGN.md §4 screen 4): the send queue, slimmed from
 * the old Sync screen. Each row: thumbnail, time, honest state
 * (waiting / sent — waiting for the detector to confirm / sent ✓ /
 * failed + reason). Delivery is claimed ONLY after the detector's
 * filing ack. Un-sent rows can be deleted; acked rows have already
 * given up their photo file and age out of the list after a week.
 *
 * v0.4.0 (REDESIGN-DESIGN.md §B.4): mockup screen-4 language — filter
 * chips with live counts (presentation only, over the rows already
 * loaded; no DB or logic change) and thumbnailed rows with a state
 * chip. No chevron: rows open nothing.
 */
class QueueActivity : Activity() {
    private lateinit var tabs: Ui.TabRoot
    private lateinit var listCol: LinearLayout
    private lateinit var chipsCol: LinearLayout
    private lateinit var summaryText: TextView

    /** null = All; otherwise one of Example.SYNC_*. */
    private var filter: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        with(Ui) {
            modernWindow()
            tabs = tabRoot(Ui.Tab.LESSONS)
            val col = tabs.column
            col.addView(title("Waiting / Sent"))
            summaryText = text("")
            col.addView(summaryText)
            col.addView(primaryButton("Send now", iconRes("ic_send")) {
                SendRunner.kick(this@QueueActivity) { render() }
            })
            chipsCol = LinearLayout(this@QueueActivity).apply {
                orientation = LinearLayout.HORIZONTAL
            }
            val chipsScroll = HorizontalScrollView(this@QueueActivity).apply {
                isHorizontalScrollBarEnabled = false
                addView(chipsCol)
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { setMargins(0, dp(6), 0, dp(2)) }
            }
            col.addView(chipsScroll)
            listCol = LinearLayout(this@QueueActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            col.addView(listCol)
            col.addView(text(
                "A photo counts as sent only when the detector in Home Assistant " +
                    "confirms it filed the lesson. Anything unconfirmed waits here " +
                    "and retries by itself.", 13f, Ui.DIM))
            setContentView(tabs.root)
        }
        render()
    }

    override fun onResume() {
        super.onResume()
        render()
    }

    private fun render() {
        val db = LearningDb(this)
        val now = System.currentTimeMillis()
        val all = db.all()
        all.filter { QueueLogic.isAgedOutAcked(it, now) }.forEach { db.delete(it.id) }
        val rows = db.all()
        db.close()
        val waiting = QueueLogic.waitingCount(rows)
        summaryText.text = if (rows.isEmpty()) "Nothing here yet — take a photo from the home screen."
        else "$waiting waiting to send · ${rows.count { it.syncState == Example.SYNC_ACKED }} sent ✓"
        val tdb = TeachDb(this)
        val teachWaiting = ProgressLogic.teachCounts(tdb.all()).waiting
        tdb.close()
        if (::tabs.isInitialized) tabs.updateBadges(teachWaiting, waiting)
        with(Ui) {
            // Filter chips with live counts, rebuilt per render.
            chipsCol.removeAllViews()
            val counts = ProgressLogic.lessonCounts(rows)
            val chipSpecs = listOf(
                Triple("All", null, rows.size),
                Triple("Waiting", Example.SYNC_PENDING, counts.waiting),
                Triple("Sent", Example.SYNC_SENT, counts.sent),
                Triple("Filed", Example.SYNC_ACKED, counts.filed),
                Triple("Failed", Example.SYNC_FAILED, counts.failed)
            )
            for ((labelText, state, count) in chipSpecs) {
                chipsCol.addView(filterChip("$labelText ($count)", state))
            }
            listCol.removeAllViews()
            val visible = rows.filter { filter == null || it.syncState == filter }
            for (rec in visible) {
                val cardRow = card()
                val inner = LinearLayout(this@QueueActivity).apply {
                    orientation = LinearLayout.HORIZONTAL
                }
                thumbFor(rec)?.let { inner.addView(it) }
                val texts = LinearLayout(this@QueueActivity).apply {
                    orientation = LinearLayout.VERTICAL
                    setPadding(dp(12), 0, 0, 0)
                    layoutParams = LinearLayout.LayoutParams(
                        0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                }
                texts.addView(semiText(HumanTime.format(rec.capturedAt), 14f))
                val chipRow = LinearLayout(this@QueueActivity).apply {
                    orientation = LinearLayout.HORIZONTAL
                    setPadding(0, dp(6), 0, 0)
                }
                chipRow.addView(chip(QueueLogic.stateLabel(rec), chipColor(rec.syncState)))
                texts.addView(chipRow)
                if (rec.syncAttempts > 0) {
                    texts.addView(text("Attempts: ${rec.syncAttempts}", 12.5f, Ui.DIM))
                }
                inner.addView(texts)
                cardRow.addView(inner)
                if (rec.syncState != Example.SYNC_ACKED) {
                    cardRow.addView(secondaryButton("Delete this photo", danger = true) {
                        confirmDelete(rec)
                    })
                }
                listCol.addView(cardRow)
            }
        }
    }

    private fun chipColor(state: String): Int = when (state) {
        Example.SYNC_ACKED -> Ui.SUCCESS
        Example.SYNC_FAILED -> Ui.ERROR
        else -> Ui.AMBER // pending + sent
    }

    private fun filterChip(labelText: String, state: String?): TextView = with(Ui) {
        val selected = filter == state
        TextView(this@QueueActivity).apply {
            text = labelText
            textSize = 12f
            typeface = Ui.Fonts.semiBold(context)
            setTextColor(if (selected) Ui.PRIMARY else Ui.DIM)
            setPadding(dp(10), dp(5), dp(10), dp(5))
            background = if (selected) {
                rounded(100, Ui.wash(Ui.PRIMARY, 36), Ui.wash(Ui.PRIMARY, 90))
            } else {
                rounded(100, Ui.CARD, Ui.STROKE)
            }
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 0, dp(8), 0) }
            isClickable = true
            setOnClickListener {
                filter = state
                render()
            }
        }
    }

    private fun thumbFor(rec: Example): ImageView? {
        val file = File(rec.imagePath)
        if (!file.isFile) return null
        val bmp = PhotoPrep.decodeForDisplay(file, 512) ?: return null
        return with(Ui) {
            ImageView(this@QueueActivity).apply {
                setImageBitmap(bmp)
                layoutParams = LinearLayout.LayoutParams(dp(76), dp(76))
                scaleType = ImageView.ScaleType.CENTER_CROP
                clipToOutline = true
                outlineProvider = roundOutline(12)
            }
        }
    }

    private fun confirmDelete(rec: Example) {
        AlertDialog.Builder(this)
            .setTitle("Delete this photo?")
            .setMessage("It hasn't been confirmed as sent, so deleting it here " +
                "removes the lesson for good.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete") { _, _ ->
                val db = LearningDb(this)
                db.delete(rec.id)
                db.close()
                File(rec.imagePath).delete()
                // Deleting the lesson frees its picture for a fresh
                // send (same rule as a permanent failure releasing it).
                val hashFile = File(filesDir, PhotoDedupe.FILE_NAME)
                val hashes = PhotoDedupe.load(hashFile)
                hashes.releaseForEvent(rec.id)
                hashes.save(hashFile)
                render()
            }
            .show()
    }
}
