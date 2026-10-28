package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

/**
 * One teach question, big: "Is this <pet>?" — Yes / Not <pet> /
 * Draw the box. A REQUESTED picture (SPEC §14, teach on demand)
 * opens here in requested mode instead: no AI verdict exists for
 * it, so Yes/Not are hidden and Draw the box is the answer.
 * Answering composes the answer on the question row,
 * kicks a sync run and returns to the list — the user never waits
 * on the network here (the OutlineActivity send philosophy).
 * The picture is the add-on's view copy, unsealed in memory; the
 * box drawn on it is in the same frame fractions, so it serialises
 * exactly like a v2 lesson box.
 */
class TeachQuestionActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var titleText: TextView
    private lateinit var imageView: ImageView
    private lateinit var metaText: TextView
    private lateinit var statusText: TextView
    private lateinit var yesButton: Button
    private lateinit var noButton: Button
    private lateinit var drawButton: Button
    private var questionId: String = ""

    /** SPEC §14: a requested picture has no AI verdict to agree or
     *  disagree with — Yes/Not are hidden; Draw the box is the way
     *  to answer it (the same boxed teach answer on the same id). */
    private var requestedMode: Boolean = false

    private val changeListener: () -> Unit = { runOnUiThread { render() } }

    @Deprecated("framework pattern (no AndroidX in this app)")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_OUTLINE) return
        // The transient plaintext working copy dies here, whatever
        // happened in Outline (answer composed or backed out).
        TeachDb.workingCopyFile(this, questionId).delete()
        if (resultCode != RESULT_OK || data == null) return
        val box = YoloBox(
            data.getFloatExtra(OutlineActivity.EXTRA_BOX_X, 0f),
            data.getFloatExtra(OutlineActivity.EXTRA_BOX_Y, 0f),
            data.getFloatExtra(OutlineActivity.EXTRA_BOX_W, 0f),
            data.getFloatExtra(OutlineActivity.EXTRA_BOX_H, 0f))
        if (!box.isValid()) return
        // Re-check the store before composing (prep §4.2): the
        // question may have been withdrawn while the box was drawn.
        val db = TeachDb(this)
        val row = db.get(questionId)
        if (row == null || row.withdrawn || !TeachLogic.isAnswerable(row.state)) {
            db.close()
            Toast.makeText(this, WITHDRAWN_LINE, Toast.LENGTH_LONG).show()
            finish()
            return
        }
        db.composeAnswer(questionId, TeachContract.VERDICT_BOXED, box, IsoTime.nowIso())
        db.close()
        TeachRunner.kick(this)
        finish()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        questionId = intent.getStringExtra(EXTRA_QUESTION_ID) ?: ""
        val pairing = settings.pairing()
        if (pairing == null || questionId.isEmpty()) {
            // No pairing, no Teach — the list shows the guidance.
            finish()
            return
        }
        val pet = pairing.petDisplay()
        val db0 = TeachDb(this)
        requestedMode = db0.get(questionId)?.requested == true
        db0.close()
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            // Mockup screen-3 LAYOUT (its invented label flow is NOT
            // built): photo header card first, then the big question,
            // then full-width choice rows. Answers still send on tap.
            val photoCard = card()
            imageView = ImageView(this@TeachQuestionActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT)
                // The WHOLE frame, always: FIT_CENTER with
                // adjustViewBounds sizes the view to the picture's
                // own shape instead of filling (and cropping) a
                // fixed-height card — the owner must see all of
                // the picture to judge what the AI was unsure
                // about (v0.4.5: CENTER_CROP cut the edges off,
                // which is exactly where the animal often is).
                scaleType = ImageView.ScaleType.FIT_CENTER
                adjustViewBounds = true
            }
            photoCard.addView(imageView)
            col.addView(photoCard)
            titleText = semiText(
                if (requestedMode) TeachLogic.requestedTitle() else "Is this $pet?", 20f)
            col.addView(titleText)
            metaText = text("", 14f, Ui.DIM)
            col.addView(metaText)
            statusText = text("", 15f, Ui.PRIMARY)
            col.addView(statusText)
            yesButton = primaryButton(
                "Yes — that's $pet", iconRes("ic_check")) { answer(TeachContract.VERDICT_YES) }
            col.addView(yesButton)
            noButton = secondaryButton(
                "Not $pet", iconRes = iconRes("ic_x")) { answer(TeachContract.VERDICT_NO) }
            col.addView(noButton)
            if (requestedMode) {
                yesButton.visibility = View.GONE
                noButton.visibility = View.GONE
            }
            drawButton = secondaryButton(
                "Draw the box", iconRes = iconRes("ic_draw")) { drawBox() }
            col.addView(drawButton)
            col.addView(secondaryButton("Back") { finish() })
            setContentView(scroll)
        }
    }

    override fun onResume() {
        super.onResume()
        TeachEvents.add(changeListener)
        render()
    }

    override fun onPause() {
        TeachEvents.remove(changeListener)
        super.onPause()
    }

    private fun render() {
        val pairing = settings.pairing() ?: return
        val db = TeachDb(this)
        val row = db.get(questionId)
        if (row == null || row.withdrawn) {
            db.close()
            // Withdrawn under our feet (answered in Home Assistant,
            // or pruned): the plain line, and nothing answerable.
            // A requested picture is never in the panel — its line
            // says it was replaced or cleared at the detector.
            imageView.visibility = View.GONE
            metaText.text = ""
            statusText.text = if (requestedMode) REQUESTED_GONE_LINE else WITHDRAWN_LINE
            setButtonsEnabled(false)
            return
        }
        val bytes = TeachPictures.unseal(pairing, row)
        db.close()
        if (bytes != null) {
            val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
            if (bmp != null) {
                imageView.setImageBitmap(bmp)
                imageView.visibility = View.VISIBLE
            }
        }
        // Keep the mode honest even if the row was re-read: a
        // requested row never grows Yes/Not buttons or AI wording.
        if (row.requested && !requestedMode) {
            requestedMode = true
            titleText.text = TeachLogic.requestedTitle()
            yesButton.visibility = View.GONE
            noButton.visibility = View.GONE
        }
        metaText.text = if (row.requested) {
            TeachLogic.requestedSubtitle(row.capturedAt)
        } else {
            "${TeachLogic.displayTime(row.capturedAt)}\n" +
                TeachLogic.confidenceText(row.confidence, pairing.petDisplay())
        }
        statusText.text = TeachLogic.answerStateLabel(row.state, row.lastError) ?: ""
        setButtonsEnabled(TeachLogic.isAnswerable(row.state))
    }

    private fun setButtonsEnabled(enabled: Boolean) {
        yesButton.isEnabled = enabled
        noButton.isEnabled = enabled
        drawButton.isEnabled = enabled
        val alpha = if (enabled) 1f else 0.45f
        yesButton.alpha = alpha; noButton.alpha = alpha; drawButton.alpha = alpha
    }

    private fun answer(verdict: String) {
        val db = TeachDb(this)
        val row = db.get(questionId)
        if (row == null || row.withdrawn || !TeachLogic.isAnswerable(row.state)) {
            db.close()
            render()
            return
        }
        db.composeAnswer(questionId, verdict, null, IsoTime.nowIso())
        db.close()
        AppLog.log("teach", "answer given: $verdict")
        TeachRunner.kick(this)
        finish()
    }

    /** Write the transient plaintext working copy and open Outline
     *  in teach mode on it. Outline returns the box via setResult;
     *  the copy is deleted in onActivityResult. */
    private fun drawBox() {
        val pairing = settings.pairing() ?: return
        val db = TeachDb(this)
        val row = db.get(questionId)
        val bytes = row?.let { TeachPictures.unseal(pairing, it) }
        db.close()
        if (row == null || bytes == null) {
            statusText.text = "That picture won't open — it can't be outlined."
            return
        }
        val file = TeachDb.workingCopyFile(this, questionId)
        try {
            file.writeBytes(bytes)
        } catch (e: Exception) {
            statusText.text = "That picture couldn't be prepared for outlining."
            return
        }
        val intent = Intent(this, OutlineActivity::class.java).apply {
            putExtra(OutlineActivity.EXTRA_PHOTO_PATH, file.absolutePath)
            putExtra(OutlineActivity.EXTRA_EVENT_ID, questionId)
            putExtra(OutlineActivity.EXTRA_MODE, OutlineActivity.MODE_TEACH)
            putExtra(OutlineActivity.EXTRA_QUESTION_ID, questionId)
        }
        @Suppress("DEPRECATION")
        startActivityForResult(intent, REQ_OUTLINE)
    }

    companion object {
        const val EXTRA_QUESTION_ID = "question_id"
        private const val REQ_OUTLINE = 2001
        private const val WITHDRAWN_LINE = "This one was just answered in Home Assistant."
        private const val REQUESTED_GONE_LINE =
            "This picture is gone — a newer request replaced it, or the detector cleared it."
    }
}
