package com.animaldetector.learning

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import java.io.File

/**
 * Waiting / Sent (DESIGN.md §4 screen 4): the send queue, slimmed from
 * the old Sync screen. Each row: thumbnail, time, honest state
 * (waiting / sent — waiting for the detector to confirm / sent ✓ /
 * failed + reason). Delivery is claimed ONLY after the detector's
 * filing ack. Un-sent rows can be deleted; acked rows have already
 * given up their photo file and age out of the list after a week.
 */
class QueueActivity : Activity() {
    private lateinit var listCol: LinearLayout
    private lateinit var summaryText: android.widget.TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Waiting / Sent"))
            summaryText = text("")
            col.addView(summaryText)
            col.addView(primaryButton("Send now") {
                SendRunner.kick(this@QueueActivity) { render() }
            })
            listCol = LinearLayout(this@QueueActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            col.addView(listCol)
            col.addView(text(
                "A photo counts as sent only when the detector in Home Assistant " +
                    "confirms it filed the lesson. Anything unconfirmed waits here " +
                    "and retries by itself.", 13f, Ui.DIM))
            setContentView(scroll)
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
        with(Ui) {
            listCol.removeAllViews()
            for (rec in rows) {
                val cardRow = card()
                val thumb = thumbFor(rec)
                if (thumb != null) cardRow.addView(thumb)
                cardRow.addView(text(
                    "${rec.capturedAt}\n${QueueLogic.stateLabel(rec)}" +
                        if (rec.syncAttempts > 0) "\nAttempts: ${rec.syncAttempts}" else "",
                    14f))
                if (rec.syncState != Example.SYNC_ACKED) {
                    cardRow.addView(bigButton("Delete this photo") { confirmDelete(rec) })
                }
                listCol.addView(cardRow)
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
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(140))
                scaleType = ImageView.ScaleType.FIT_CENTER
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
