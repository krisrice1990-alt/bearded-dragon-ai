package com.animaldetector.learning

import android.app.Activity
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

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val path = intent.getStringExtra(EXTRA_PHOTO_PATH)
        eventId = intent.getStringExtra(EXTRA_EVENT_ID)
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
            statusText = text("", 15f, Ui.ACCENT)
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
            col.addView(text(
                "Drag on the picture to draw the green outline tight around $pet. " +
                    "Drag inside it to move it, drag a corner to resize. " +
                    "The AI learns from what's inside the outline.",
                13f, Ui.DIM))
            col.addView(bigButton("Clear outline") {
                draw.box = null
                refreshSendState()
            })
            sendButton = primaryButton("Send this to the AI") { send() }
            col.addView(sendButton)
            col.addView(bigButton("Retake photo") {
                photoFile?.delete()
                finish()
            })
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
        val src = photoFile ?: return
        val id = eventId ?: return
        val box = draw.box
        if (box == null || !box.isValid()) {
            refreshSendState()
            return
        }
        sendButton.isEnabled = false
        statusText.text = "Preparing the photo…"
        thread {
            val dest = File(LearningDb.imagesDir(this), "$id.jpg")
            val fits = PhotoPrep.writeSendCopy(src, dest)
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
    }
}
