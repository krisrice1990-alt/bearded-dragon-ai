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
 * Draw the box. Answering composes the answer on the question row,
 * kicks a sync run and returns to the list — the user never waits
 * on the network here (the OutlineActivity send philosophy).
 * The picture is the add-on's view copy, unsealed in memory; the
 * box drawn on it is in the same frame fractions, so it serialises
 * exactly like a v2 lesson box.
 */
class TeachQuestionActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var imageView: ImageView
    private lateinit var metaText: TextView
    private lateinit var statusText: TextView
    private lateinit var yesButton: Button
    private lateinit var noButton: Button
    private lateinit var drawButton: Button
    private var questionId: String = ""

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
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Is this $pet?"))
            imageView = ImageView(this@TeachQuestionActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(320))
                scaleType = ImageView.ScaleType.FIT_CENTER
            }
            col.addView(imageView)
            metaText = text("", 14f, Ui.DIM)
            col.addView(metaText)
            statusText = text("", 15f, Ui.ACCENT)
            col.addView(statusText)
            yesButton = primaryButton("Yes — that's $pet") { answer(TeachContract.VERDICT_YES) }
            col.addView(yesButton)
            noButton = bigButton("Not $pet") { answer(TeachContract.VERDICT_NO) }
            col.addView(noButton)
            drawButton = bigButton("Draw the box") { drawBox() }
            col.addView(drawButton)
            col.addView(bigButton("Back") { finish() })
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
            imageView.visibility = View.GONE
            metaText.text = ""
            statusText.text = WITHDRAWN_LINE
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
        metaText.text = "${TeachLogic.displayTime(row.capturedAt)}\n" +
            TeachLogic.confidenceText(row.confidence, pairing.petDisplay())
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
    }
}
