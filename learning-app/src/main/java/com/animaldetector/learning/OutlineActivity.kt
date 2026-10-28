package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.io.File
import kotlin.concurrent.thread

/**
 * Outline (DESIGN.md §4 screen 3): the just-taken photo on the
 * DrawingView, ONE green box around the pet. "Send this to the AI" is
 * disabled until a box exists. Sending prepares the downscaled send
 * copy, enqueues the lesson, kicks a send run and goes Home — the
 * user never waits on the network on this screen.
 */
class OutlineActivity : Activity() {
    private lateinit var draw: DrawingView
    private lateinit var statusText: TextView
    private lateinit var sendButton: android.widget.Button
    private var photoFile: File? = null
    private var eventId: String? = null
    private var teachMode: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val path = intent.getStringExtra(EXTRA_PHOTO_PATH)
        eventId = intent.getStringExtra(EXTRA_EVENT_ID)
        teachMode = intent.getStringExtra(EXTRA_MODE) == MODE_TEACH
        val file = path?.let { File(it) }
        photoFile = file
        val settings = SettingsStore(this)
        val pet = settings.pairing()?.petDisplay() ?: "your pet"
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Outline $pet"))
            if (file == null || !file.isFile) {
                col.addView(text("That photo is gone — go back and take it again."))
                setContentView(scroll)
                return
            }
            val bmp = PhotoPrep.decodeForDisplay(file)
            if (bmp == null) {
                col.addView(text("That photo couldn't be read — go back and take it again."))
                setContentView(scroll)
                return
            }
            statusText = text("", 15f, Ui.PRIMARY)
            col.addView(statusText)
            draw = DrawingView(this@OutlineActivity).apply {
                bitmap = bmp
                onBoxChanged = { refreshSendState() }
                val viewW = resources.displayMetrics.widthPixels - dp(40)
                val hPx = ImageFit.canvasHeightPx(viewW, bmp.width, bmp.height, dp(280), dp(620))
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, hPx)
            }
            col.addView(draw)
            // Tips card (mockup screen-2 language): the existing
            // instruction words, verbatim, in a card with the
            // lightbulb chip.
            val tipsCard = card()
            val tipsHead = LinearLayout(this@OutlineActivity).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = android.view.Gravity.CENTER_VERTICAL
            }
            val tipsChip = LinearLayout(this@OutlineActivity).apply {
                gravity = android.view.Gravity.CENTER
                background = rounded(12, Ui.wash(Ui.AMBER, 38), null)
                layoutParams = LinearLayout.LayoutParams(dp(42), dp(42))
            }
            tipsChip.addView(iconView(iconRes("ic_tips"), Ui.AMBER_LIGHT, 22))
            tipsHead.addView(tipsChip)
            tipsHead.addView(semiText("Drawing tips", 14f).apply {
                setPadding(dp(10), 0, 0, 0)
            })
            tipsCard.addView(tipsHead)
            tipsCard.addView(text(
                "Drag on the picture to draw the green outline tight around $pet. " +
                    "Drag inside it to move it, drag a corner to resize. " +
                    "The AI learns from what's inside the outline.",
                13f, Ui.DIM))
            col.addView(tipsCard)
            col.addView(secondaryButton("Clear outline", iconRes = iconRes("ic_x")) {
                draw.box = null
                refreshSendState()
            })
            sendButton = primaryButton(
                if (teachMode) "Use this outline as your answer" else "Send this to the AI",
                iconRes("ic_send")
            ) { send() }
            col.addView(sendButton)
            if (teachMode) {
                // The picture is the question store's working copy —
                // its lifecycle belongs to the store, never deleted here.
                col.addView(secondaryButton("Back without answering") { finish() })
            } else {
                col.addView(secondaryButton("Retake photo") {
                    photoFile?.delete()
                    finish()
                })
            }
            setContentView(scroll)
        }
        refreshSendState()
    }

    private fun refreshSendState() {
        val hasBox = draw.box?.isValid() == true
        sendButton.isEnabled = hasBox
        sendButton.alpha = if (hasBox) 1f else 0.45f
        statusText.text = if (hasBox) "✓ Outline drawn — ready to send."
        else "No outline yet — draw the box around him first, then Send unlocks."
    }

    private fun send() {
        val box = draw.box
        if (box == null || !box.isValid()) {
            refreshSendState()
            return
        }
        if (teachMode) {
            // Teach mode (prep §3.4): return the box to the question
            // screen, which composes the answer. NO lesson Example,
            // NO PhotoDedupe, NO images/ copy, NO source deletion.
            setResult(RESULT_OK, Intent().apply {
                putExtra(EXTRA_BOX_X, box.x)
                putExtra(EXTRA_BOX_Y, box.y)
                putExtra(EXTRA_BOX_W, box.w)
                putExtra(EXTRA_BOX_H, box.h)
            })
            finish()
            return
        }
        val src = photoFile ?: return
        val id = eventId ?: return
        sendButton.isEnabled = false
        statusText.text = "Preparing the photo…"
        thread {
            val dest = File(LearningDb.imagesDir(this), "$id.jpg")
            val fits = PhotoPrep.writeSendCopy(src, dest)
            // Same-picture guard (v0.2.1): both input paths (camera,
            // saved picture) converge here, so this is where the
            // prepared bytes are hashed and checked before queueing.
            val hashFile = File(filesDir, PhotoDedupe.FILE_NAME)
            val hashes = PhotoDedupe.load(hashFile)
            val hash = if (dest.isFile && dest.length() > 0L) {
                try {
                    PhotoDedupe.sha256Hex(dest)
                } catch (e: Exception) {
                    null
                }
            } else null
            val match = hash?.let { hashes.check(it) } ?: PhotoDedupe.Match.NONE
            if (match != PhotoDedupe.Match.NONE) {
                dest.delete()
                src.delete()
                runOnUiThread {
                    Toast.makeText(
                        this,
                        if (match == PhotoDedupe.Match.FILED)
                            "Already sent — this photo is already in the learning."
                        else
                            "Already waiting to send — this photo is in the queue.",
                        Toast.LENGTH_LONG).show()
                    finish()
                }
                return@thread
            }
            if (hash != null) {
                hashes.markWaiting(hash, id)
                hashes.save(hashFile)
            }
            val rec = Example(
                id = id,
                capturedAt = IsoTime.nowIso(),
                confirmedLabel = Labels.BEARDED_DRAGON,
                box = box,
                cameraId = ContractV2.CAMERA_ID,
                verification = Labels.CONFIRMED,
                imagePath = dest.absolutePath,
                syncState = Example.SYNC_PENDING
            )
            val db = LearningDb(this)
            try {
                db.insert(rec)
            } finally {
                db.close()
            }
            src.delete() // the full-res camera original; the send copy is the queue's photo
            runOnUiThread {
                Toast.makeText(
                    this,
                    if (fits) "Queued — sending to Home Assistant."
                    else "Queued — that photo stayed very large, sending may refuse it.",
                    Toast.LENGTH_LONG).show()
                SendRunner.kick(this)
                finish()
            }
        }
    }

    companion object {
        const val EXTRA_PHOTO_PATH = "photo_path"
        const val EXTRA_EVENT_ID = "event_id"
        const val EXTRA_MODE = "mode"
        const val MODE_LESSON = "lesson"
        const val MODE_TEACH = "teach"
        const val EXTRA_QUESTION_ID = "question_id"
        const val EXTRA_BOX_X = "box_x"
        const val EXTRA_BOX_Y = "box_y"
        const val EXTRA_BOX_W = "box_w"
        const val EXTRA_BOX_H = "box_h"
    }
}
