package com.animaldetector.learning

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.concurrent.thread

/**
 * Screen capture source: Kris watches the terrarium camera in the Tapo
 * app (the manufacturer's app), so this captures frames from the phone
 * screen itself — with Android's per-session permission prompt — while
 * he watches there. Captures include whatever is on screen (buttons,
 * overlays); fullscreen in the Tapo app is cleanest. Frames another app
 * protects (FLAG_SECURE) come out black and are refused with an
 * explanation instead of being saved.
 */
class ScreenCaptureActivity : Activity() {
    private lateinit var status: TextView
    private lateinit var preview: ImageView
    private val projectionManager by lazy {
        getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Screen capture"))
            col.addView(text(
                "Watch the camera in the Tapo app like you normally do, and capture " +
                    "frames from your screen to label here.\n\n" +
                    "• Android asks your permission every session — that's its rule, not the app's.\n" +
                    "• The capture includes whatever is on screen. In the Tapo app, go " +
                    "fullscreen for the cleanest frames.\n" +
                    "• If the Tapo app blocks capture, frames come out black — this app " +
                    "detects that and refuses to save them.",
                14f, Ui.TEXT))
            status = text("No capture session running.")
            col.addView(status)
            preview = ImageView(this@ScreenCaptureActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(260))
                scaleType = ImageView.ScaleType.FIT_CENTER
                setBackgroundColor(Ui.PANEL)
            }
            col.addView(preview)
            col.addView(bigButton("Start screen capture") { startConsent() })
            col.addView(bigButton("Capture frame now") { captureNow() })
            col.addView(bigButton("Outline & label captures (Library)") {
                startActivity(Intent(this@ScreenCaptureActivity, LibraryActivity::class.java))
            })
            col.addView(bigButton("Stop session") {
                startService(Intent(this@ScreenCaptureActivity, CaptureService::class.java)
                    .setAction(CaptureService.ACTION_STOP))
                status.text = "Session stopped."
            })
            col.addView(text(
                "While a session runs: switch to the Tapo app, watch fullscreen, and use " +
                    "the Dragon Learning notification's “Capture frame” button — or come " +
                    "back here and tap Capture frame now.",
                13f, Ui.DIM))
            setContentView(scroll)
        }
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 7)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshPreview()
    }

    private fun startConsent() {
        @Suppress("DEPRECATION")
        startActivityForResult(projectionManager.createScreenCaptureIntent(), REQ_CONSENT)
    }

    @Deprecated("Framework-only build; ActivityResult API needs AndroidX")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_CONSENT) return
        if (resultCode != RESULT_OK || data == null) {
            status.text = "Screen capture not allowed — Android needs your OK each session."
            return
        }
        val svc = Intent(this, CaptureService::class.java).apply {
            putExtra(CaptureService.EXTRA_RESULT_CODE, resultCode)
            putExtra(CaptureService.EXTRA_DATA, data)
        }
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(svc) else startService(svc)
        status.text = "Session starting… switch to the Tapo app, then capture from the " +
            "notification or back here."
    }

    private fun captureNow() {
        thread {
            val (msg, rec) = ScreenCaptureSaver.saveLatestRecord(this)
            runOnUiThread {
                status.text = msg
                refreshPreview()
                if (rec != null) AskVerdict.ask(this, rec.id)
            }
        }
    }

    private fun refreshPreview() {
        val bytes = ScreenFrameHolder.jpeg
        if (bytes != null) {
            preview.setImageBitmap(BitmapFactory.decodeByteArray(bytes, 0, bytes.size))
            if (ScreenFrameHolder.sessionActive) {
                status.text = "Session running — this is what the screen capture sees right now."
            }
        } else if (ScreenFrameHolder.sessionActive) {
            status.text = "Session running — waiting for the first frame…"
        }
        ScreenFrameHolder.lastError?.let { status.text = it }
    }

    companion object {
        private const val REQ_CONSENT = 42
    }
}
