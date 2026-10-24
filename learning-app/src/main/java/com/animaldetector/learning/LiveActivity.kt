package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import android.widget.VideoView
import java.io.File
import java.util.UUID
import kotlin.concurrent.thread

/**
 * Live view. Primary route: HA camera_proxy snapshots refreshed ~every 2s.
 * Option: direct Tapo C200 RTSP via VideoView (best-effort, LAN only).
 * Capture saves the current HA frame and opens it in the Label screen.
 * View-only: no PTZ controls, by design.
 */
class LiveActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var image: ImageView
    private lateinit var video: VideoView
    private lateinit var status: TextView
    private var modeRtsp = false
    private var lastFrame: ByteArray? = null
    private val handler = Handler(Looper.getMainLooper())
    private var refreshing = false
    private val tick = object : Runnable {
        override fun run() {
            if (!modeRtsp) refreshOnce()
            handler.postDelayed(this, 2000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val col = LinearLayout(this@LiveActivity).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(18), dp(20), dp(18), dp(24))
                background = android.graphics.drawable.GradientDrawable(
                    android.graphics.drawable.GradientDrawable.Orientation.TOP_BOTTOM,
                    intArrayOf(Ui.BG_TOP, Ui.BG_BOT))
            }
            col.addView(title("Live — ${settings.cameraEntity}"))
            status = text("Starting…")
            col.addView(status)
            image = ImageView(this@LiveActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(300)
                )
                scaleType = ImageView.ScaleType.FIT_CENTER
                background = rounded(16, android.graphics.Color.BLACK)
            }
            col.addView(image)
            video = VideoView(this@LiveActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(300)
                )
                visibility = View.GONE
                setOnErrorListener { _, what, extra ->
                    status.text = "RTSP error (what=$what extra=$extra). Check the camera IP, " +
                        "Camera Account, and that phone + camera share the LAN."
                    true
                }
            }
            col.addView(video)
            col.addView(bigButton("Capture frame") { capture() })
            col.addView(bigButton("Switch to Tapo RTSP / HA view") { toggleMode() })
            col.addView(text(
                "RTSP uses your Tapo Camera Account (Settings). HA snapshot view is the default.",
                13f, Ui.DIM))
            setContentView(col)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshing = true
        handler.post(tick)
    }

    override fun onPause() {
        super.onPause()
        refreshing = false
        handler.removeCallbacks(tick)
        if (video.isPlaying) video.stopPlayback()
    }

    private fun toggleMode() {
        modeRtsp = !modeRtsp
        if (modeRtsp) {
            val url = settings.tapoRtspUrl()
            if (url == null) {
                modeRtsp = false
                status.text = "RTSP not configured: set Tapo IP + Camera Account in Settings."
                return
            }
            image.visibility = View.GONE
            video.visibility = View.VISIBLE
            status.text = "RTSP: connecting to the camera on your LAN…"
            video.setVideoURI(Uri.parse(url))
            video.start()
        } else {
            if (video.isPlaying) video.stopPlayback()
            video.visibility = View.GONE
            image.visibility = View.VISIBLE
            status.text = "HA snapshot view."
        }
    }

    private fun refreshOnce() {
        if (!refreshing) return
        if (!settings.haConfigured()) {
            status.text = "Not set up yet — the camera picture comes from Home Assistant. " +
                "Go back → Settings, add your HA address + long-lived token, " +
                "then tap Test connection there."
            return
        }
        thread {
            try {
                val bytes = HaClient(settings).fetchSnapshot(settings.cameraEntity)
                lastFrame = bytes
                val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                val now = java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.US)
                    .format(java.util.Date())
                runOnUiThread {
                    image.setImageBitmap(bmp)
                    status.text = "Live — last frame $now (refreshes every ~2s)"
                }
            } catch (e: Exception) {
                runOnUiThread {
                    status.text = e.message ?: "Camera unreachable."
                }
            }
        }
    }

    private fun capture() {
        val frame = lastFrame
        if (modeRtsp) {
            Toast.makeText(this, "Capture uses the HA snapshot view in v0.1 — switch back to HA view.", Toast.LENGTH_LONG).show()
            return
        }
        if (frame == null) {
            Toast.makeText(this, "No frame yet — wait for the live view.", Toast.LENGTH_SHORT).show()
            return
        }
        status.text = "Saving frame…"
        thread {
            val id = UUID.randomUUID().toString()
            val file = File(LearningDb.imagesDir(this), "$id.jpg")
            file.writeBytes(frame)
            // Best-effort AI prefill from the add-on's presence entity.
            val presence = try { HaClient(settings).fetchPresence(settings.cameraEntity) } catch (e: Exception) { null }
            val rec = Example(
                id = id,
                imagePath = file.absolutePath,
                capturedAt = IsoTime.nowIso(),
                confirmedLabel = Labels.BEARDED_DRAGON,
                cameraId = settings.cameraEntity,
                modelName = settings.modelName.ifEmpty { null },
                modelVersion = settings.modelVersion.ifEmpty { null },
                aiPrediction = presence?.let { if (it.present) Labels.BEARDED_DRAGON else Labels.NO_DRAGON },
                aiConfidence = presence?.confidence,
                verification = Labels.UNCONFIRMED
            )
            val db = LearningDb(this)
            db.insert(rec)
            db.close()
            runOnUiThread {
                status.text = "Frame saved — asking the detector…"
                AskVerdict.ask(this, id)
            }
        }
    }
}
