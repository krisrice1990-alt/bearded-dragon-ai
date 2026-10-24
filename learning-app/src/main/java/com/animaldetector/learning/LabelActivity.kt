package com.animaldetector.learning

import android.app.Activity
import android.app.AlertDialog
import android.graphics.BitmapFactory
import android.os.Bundle
import android.view.ViewGroup
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import java.io.File
import kotlin.concurrent.thread

/**
 * Label / correct one example: draw or adjust the dragon box, pick the
 * detection label + behaviour tag, set verification (confirmed/corrected),
 * notes. AI prediction, when the add-on's presence entity was reachable at
 * capture time, is shown for comparison — it is never treated as the label.
 */
class LabelActivity : Activity() {
    private var exampleId: String? = null
    private var record: Example? = null
    private lateinit var draw: DrawingView
    private lateinit var labelSpinner: Spinner
    private lateinit var behaviourSpinner: Spinner
    private lateinit var verificationSpinner: Spinner
    private lateinit var notesInput: EditText
    private lateinit var aiText: TextView
    private lateinit var boxStatus: TextView
    private lateinit var askCard: LinearLayout

    private val behaviourItems = listOf("none") + Labels.BEHAVIOUR_TAGS

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        exampleId = intent.getStringExtra("example_id")
        val db = LearningDb(this)
        record = exampleId?.let { db.get(it) }
        db.close()
        val rec = record
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Label example"))
            if (rec == null) {
                col.addView(text("Example not found. Capture a frame from Live view first."))
                setContentView(scroll)
                return
            }
            aiText = text(aiSummary(rec))
            col.addView(aiText)
            // "Is this him?" ask card (v0.1.8): when the detector has a
            // verdict and nobody has answered yet, ask right at the top.
            askCard = LinearLayout(this@LabelActivity).apply {
                orientation = LinearLayout.VERTICAL
                background = rounded(16, Ui.SURFACE)
                setPadding(dp(14), dp(12), dp(14), dp(12))
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { setMargins(0, dp(6), 0, dp(8)) }
                visibility = android.view.View.GONE
            }
            col.addView(askCard)
            renderAskCard(rec)
            // No verdict on this record yet (e.g. a screen capture taken
            // before v0.1.10, or HA was unreachable then): fetch the
            // detector's read now so the question can still be asked.
            if (rec.aiPrediction == null && rec.verification == Labels.UNCONFIRMED) {
                val id = rec.id
                thread {
                    val fresh = AskVerdict.fetchInto(this@LabelActivity, id)
                    if (fresh?.aiPrediction != null) {
                        runOnUiThread {
                            aiText.text = aiSummary(fresh)
                            renderAskCard(fresh)
                        }
                    }
                }
            }
            boxStatus = text("", 15f, Ui.ACCENT)
            col.addView(boxStatus)
            draw = DrawingView(this@LabelActivity).apply {
                val bmp = BitmapFactory.decodeFile(rec.imagePath)
                bitmap = bmp
                box = if (rec.confirmedLabel == Labels.BEARDED_DRAGON) rec.box else null
                border = rec.border ?: SettingsStore(this@LabelActivity).borderFor(rec.cameraId)
                onBoxChanged = { refreshBoxStatus() }
                // Size the canvas to the photo's shape (a fixed strip made
                // portrait screen captures tiny). Width = screen minus the
                // column padding; height follows the aspect, clamped.
                val viewW = resources.displayMetrics.widthPixels - dp(40)
                val hPx = if (bmp != null) ImageFit.canvasHeightPx(
                    viewW, bmp.width, bmp.height, dp(280), dp(620)) else dp(320)
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, hPx)
            }
            col.addView(draw)
            col.addView(text(
                "Two rectangles live on this picture:\n" +
                    "• the green OUTLINE around him — teaches the AI where he is\n" +
                    "• the blue dashed BORDER around the whole enclosure — dataset " +
                    "exports crop to it, cutting out phone buttons and the room\n" +
                    "Pick which one you're drawing, then drag on the picture. Drag " +
                    "inside to move, drag a corner to resize. The border is " +
                    "remembered for this camera, so you usually draw it once.",
                13f, Ui.DIM))
            col.addView(bigButton("✏ Draw: his outline (green)") {
                draw.editBorder = false
                refreshBoxStatus()
            })
            col.addView(bigButton("▦ Draw: enclosure border (blue)") {
                draw.editBorder = true
                refreshBoxStatus()
            })
            col.addView(bigButton("Clear the one I'm drawing") {
                if (draw.editBorder) draw.border = null else draw.box = null
                refreshBoxStatus()
            })
            refreshBoxStatus()

            col.addView(label("Detection label (trains the model)"))
            labelSpinner = spinner(
                Labels.CONFIRMED_LABELS,
                Labels.CONFIRMED_LABELS.indexOf(rec.confirmedLabel).coerceAtLeast(0)
            )
            col.addView(labelSpinner)

            col.addView(label("Behaviour tag (metadata only — never a model class)"))
            behaviourSpinner = spinner(
                behaviourItems,
                behaviourItems.indexOf(rec.behaviourTag ?: "none").coerceAtLeast(0)
            )
            col.addView(behaviourSpinner)

            col.addView(label("Verification"))
            verificationSpinner = spinner(
                Labels.VERIFICATIONS,
                Labels.VERIFICATIONS.indexOf(rec.verification).coerceAtLeast(0)
            )
            col.addView(verificationSpinner)

            col.addView(label("Notes"))
            notesInput = input("Optional notes", rec.notes)
            col.addView(notesInput)

            col.addView(bigButton("Save label") { save() })
            col.addView(bigButton("Delete this example") { confirmDelete() })
            setContentView(scroll)
        }
        // If no AI prediction was attached at capture, try HA once more now.
        if (rec != null && rec.aiPrediction == null) {
            val settings = SettingsStore(this)
            thread {
                val p = try { HaClient(settings).fetchPresence(settings.cameraEntity) } catch (e: Exception) { null }
                if (p != null) {
                    val updated = rec.copy(
                        aiPrediction = if (p.present) Labels.BEARDED_DRAGON else Labels.NO_DRAGON,
                        aiConfidence = p.confidence
                    )
                    record = updated
                    runOnUiThread { aiText.text = aiSummary(updated) }
                }
            }
        }
    }

    private fun refreshBoxStatus() {
        val drawing = if (draw.editBorder) "enclosure border (blue)" else "his outline (green)"
        val outline = if (draw.box != null) "✓ outline" else "no outline yet"
        val border = if (draw.border != null) "✓ enclosure border" else "no border yet"
        boxStatus.text = "Drawing: $drawing · $outline · $border"
    }

    /** (Re)build the "Is this him?" ask card for a record. */
    private fun renderAskCard(r: Example) {
      with(Ui) {
        askCard.removeAllViews()
        if (!AskLogic.shouldAsk(r.aiPrediction, r.verification)) {
            askCard.visibility = android.view.View.GONE
            return
        }
        val present = r.aiPrediction == Labels.BEARDED_DRAGON
        askCard.addView(text(AskLogic.questionTitle(present), 19f, Ui.ACCENT))
        askCard.addView(text(AskLogic.verdictText(present, r.aiConfidence), 15f))
        askCard.addView(primaryButton("✓ Yes, that's right") {
            labelSpinner.setSelection(
                Labels.CONFIRMED_LABELS.indexOf(r.aiPrediction).coerceAtLeast(0))
            verificationSpinner.setSelection(
                Labels.VERIFICATIONS.indexOf(Labels.CONFIRMED).coerceAtLeast(0))
            save()
        })
        askCard.addView(bigButton("✗ No — I'll fix it below") {
            askCard.visibility = android.view.View.GONE
        })
        askCard.visibility = android.view.View.VISIBLE
      }
    }

    private fun aiSummary(rec: Example): String = when (rec.aiPrediction) {
        null -> "AI prediction: none available (add-on/HA not reachable at capture)."
        else -> "AI prediction: ${rec.aiPrediction}" +
            (rec.aiConfidence?.let { " (confidence %.2f)".format(it) } ?: "") +
            " — confirm it or correct it below."
    }

    private fun save() {
        val rec = record ?: return
        val label = Labels.CONFIRMED_LABELS[labelSpinner.selectedItemPosition]
        val behaviour = behaviourItems[behaviourSpinner.selectedItemPosition]
            .takeIf { it != "none" }
        val verification = Labels.VERIFICATIONS[verificationSpinner.selectedItemPosition]
        val box = if (label == Labels.NO_DRAGON) null else draw.box
        if (label == Labels.BEARDED_DRAGON && box == null) {
            Toast.makeText(this, "No box drawn — saving without one (counts as an unboxed example).", Toast.LENGTH_LONG).show()
        }
        val newBorder = draw.border
        if (newBorder != null) SettingsStore(this).setBorderFor(rec.cameraId, newBorder)
        val edited = rec.copy(
            confirmedLabel = label,
            behaviourTag = behaviour,
            box = box,
            border = newBorder,
            verification = verification,
            notes = notesInput.text.toString(),
            // Editing an already-acked record means it must be sent again.
            syncState = if (rec.syncState == Example.SYNC_ACKED) Example.SYNC_PENDING else rec.syncState,
            exported = false
        )
        val db = LearningDb(this)
        db.update(edited)
        db.close()
        Toast.makeText(this, "Saved.", Toast.LENGTH_SHORT).show()
        finish()
    }

    private fun confirmDelete() {
        val rec = record ?: return
        AlertDialog.Builder(this)
            .setTitle("Delete example?")
            .setMessage("The image and its label will be removed from this phone. This cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete") { _, _ ->
                val db = LearningDb(this)
                db.delete(rec.id)
                db.close()
                File(rec.imagePath).delete()
                finish()
            }
            .show()
    }
}
