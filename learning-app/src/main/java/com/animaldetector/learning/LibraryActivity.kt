package com.animaldetector.learning

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Bundle
import android.view.ViewGroup
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.Spinner
import java.io.File

/**
 * Collected examples: thumbnails, text search, filters for
 * label / behaviour / verification / sync_state. Tap a row (or Edit) to
 * reopen it in the Label screen; Delete asks first.
 */
class LibraryActivity : Activity() {
    private lateinit var listCol: LinearLayout
    private lateinit var searchInput: EditText
    private lateinit var labelFilter: Spinner
    private lateinit var behaviourFilter: Spinner
    private lateinit var verificationFilter: Spinner
    private lateinit var syncFilter: Spinner

    private val all = "All"
    private val behaviourItems = listOf(all) + Labels.BEHAVIOUR_TAGS

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Library"))
            searchInput = input("Search notes / labels")
            col.addView(searchInput)
            col.addView(label("Label"))
            labelFilter = spinner(listOf(all) + Labels.CONFIRMED_LABELS)
            col.addView(labelFilter)
            col.addView(label("Behaviour"))
            behaviourFilter = spinner(behaviourItems)
            col.addView(behaviourFilter)
            col.addView(label("Verification"))
            verificationFilter = spinner(listOf(all) + Labels.VERIFICATIONS)
            col.addView(verificationFilter)
            col.addView(label("Sync state"))
            syncFilter = spinner(listOf(all, "pending", "sent", "acked", "failed"))
            col.addView(syncFilter)
            col.addView(bigButton("Search / refresh") { rebuild() })
            listCol = LinearLayout(this@LibraryActivity).apply { orientation = LinearLayout.VERTICAL }
            col.addView(listCol)
            setContentView(scroll)
        }
    }

    override fun onResume() {
        super.onResume()
        if (::listCol.isInitialized) rebuild()
    }

    private fun pick(spinner: Spinner, items: List<String>): String? {
        val v = items[spinner.selectedItemPosition]
        return if (v == all) null else v
    }

    private fun rebuild() {
        val db = LearningDb(this)
        val rows = db.query(
            search = searchInput.text.toString(),
            label = pick(labelFilter, listOf(all) + Labels.CONFIRMED_LABELS),
            behaviour = pick(behaviourFilter, behaviourItems),
            verification = pick(verificationFilter, listOf(all) + Labels.VERIFICATIONS),
            syncState = pick(syncFilter, listOf(all, "pending", "sent", "acked", "failed"))
        )
        db.close()
        with(Ui) {
            listCol.removeAllViews()
            if (rows.isEmpty()) {
                listCol.addView(text("No examples match. Capture one from Live view."))
                return
            }
            for (rec in rows) {
                val row = LinearLayout(this@LibraryActivity).apply {
                    orientation = LinearLayout.HORIZONTAL
                    background = rounded(16, Ui.SURFACE)
                    setPadding(dp(12), dp(10), dp(12), dp(10))
                    layoutParams = LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                    ).apply { setMargins(0, dp(4), 0, dp(4)) }
                    setOnClickListener { openLabel(rec.id) }
                }
                val thumb = ImageView(this@LibraryActivity).apply {
                    layoutParams = LinearLayout.LayoutParams(dp(72), dp(72))
                    scaleType = ImageView.ScaleType.CENTER_CROP
                    val bmp = BitmapFactory.decodeFile(rec.imagePath)
                    if (bmp != null) setImageBitmap(bmp)
                }
                row.addView(thumb)
                val askBadge = if (AskLogic.shouldAsk(rec.aiPrediction, rec.verification))
                    "\n❓ Detector has a verdict — tap to answer" else ""
                val summary = text(
                    "${rec.confirmedLabel} · ${rec.behaviourTag ?: "no behaviour"}\n" +
                        "${rec.capturedAt} · ${rec.verification} · sync: ${rec.syncState}" + askBadge,
                    14f
                ).apply { layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f) }
                row.addView(summary)
                val del = android.widget.Button(this@LibraryActivity).apply {
                    text = "Delete"
                    isAllCaps = false
                    setTextColor(Ui.ERROR)
                    background = rounded(12, Ui.SURFACE2)
                    minHeight = dp(48)
                    setOnClickListener { confirmDelete(rec) }
                }
                row.addView(del)
                listCol.addView(row)
            }
        }
    }

    private fun openLabel(id: String) {
        startActivity(Intent(this, LabelActivity::class.java).putExtra("example_id", id))
    }

    private fun confirmDelete(rec: Example) {
        AlertDialog.Builder(this)
            .setTitle("Delete example?")
            .setMessage("Remove this image and label from the phone? This cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete") { _, _ ->
                val db = LearningDb(this)
                db.delete(rec.id)
                db.close()
                File(rec.imagePath).delete()
                rebuild()
            }
            .show()
    }
}
