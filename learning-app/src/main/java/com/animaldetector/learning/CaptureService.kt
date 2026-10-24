package com.animaldetector.learning

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import java.io.ByteArrayOutputStream

/**
 * Foreground service that owns the MediaProjection for one user-granted
 * screen-capture session (Android requires a fresh system consent every
 * session). It keeps the newest frame in ScreenFrameHolder (~2 fps,
 * scaled to max 1280px wide) so the user can be watching the Tapo app
 * fullscreen and grab frames via the notification's "Capture frame"
 * action (or the button in ScreenCaptureActivity).
 *
 * Nothing is recorded continuously and nothing leaves the phone here:
 * frames only become examples when the user taps Capture.
 */
class CaptureService : Service() {

    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var thread: HandlerThread? = null
    private var lastKeepMs = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopSession()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_SNAP -> {
                // Notification button: save the frame right here, then
                // get the detector's verdict and post the "Is this him?"
                // question as its own notification (v0.1.10) — before,
                // these captures were never asked about at all.
                val (msg, rec) = ScreenCaptureSaver.saveLatestRecord(this)
                android.widget.Toast.makeText(this, msg, android.widget.Toast.LENGTH_LONG).show()
                if (rec != null) {
                    val id = rec.id
                    kotlin.concurrent.thread {
                        val updated = AskVerdict.fetchInto(this, id)
                        if (updated != null &&
                            AskLogic.shouldAsk(updated.aiPrediction, updated.verification)) {
                            postAskNotification(updated)
                        }
                    }
                }
                return START_STICKY
            }
        }
        val resultCode = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) {
            intent?.getParcelableExtra(EXTRA_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION") intent?.getParcelableExtra(EXTRA_DATA)
        }
        if (data == null) {
            ScreenFrameHolder.lastError = "Screen-capture permission data missing — start again."
            stopSelf()
            return START_NOT_STICKY
        }
        startForegroundNotification()
        try {
            val mgr = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
            projection = mgr.getMediaProjection(resultCode, data)
            projection?.registerCallback(object : MediaProjection.Callback() {
                override fun onStop() {
                    stopSession()
                }
            }, null)
            startReader()
            ScreenFrameHolder.sessionActive = true
            ScreenFrameHolder.lastError = null
        } catch (e: Exception) {
            ScreenFrameHolder.lastError = "Screen capture couldn't start: ${e.message}"
            stopSession()
            stopSelf()
        }
        return START_STICKY
    }

    /** The question, delivered as a notification the user can tap to
     *  answer on the label screen (whose ask card shows at the top). */
    private fun postAskNotification(rec: Example) {
        val channelId = "detector_ask"
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(channelId, "Detector questions",
                NotificationManager.IMPORTANCE_HIGH)
        )
        val present = rec.aiPrediction == Labels.BEARDED_DRAGON
        val open = PendingIntent.getActivity(
            this, rec.id.hashCode(),
            Intent(this, LabelActivity::class.java).putExtra("example_id", rec.id),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val n = Notification.Builder(this, channelId)
            .setContentTitle(AskLogic.questionTitle(present))
            .setContentText(AskLogic.verdictText(present, rec.aiConfidence) + " Tap to answer.")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        try {
            nm.notify(2000 + (rec.id.hashCode() and 0x3FFF), n)
        } catch (e: SecurityException) {
            // Notifications not granted: the verdict is still saved on
            // the record, and the label screen asks when it's opened.
        }
    }

    private fun startReader() {
        val metrics = resources.displayMetrics
        val maxW = 1280
        val scale = if (metrics.widthPixels > maxW) maxW.toFloat() / metrics.widthPixels else 1f
        val w = ((metrics.widthPixels * scale).toInt() / 2) * 2
        val h = ((metrics.heightPixels * scale).toInt() / 2) * 2
        thread = HandlerThread("screen-capture").apply { start() }
        val handler = Handler(thread!!.looper)
        reader = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2)
        reader?.setOnImageAvailableListener({ r ->
            val image = try { r.acquireLatestImage() } catch (e: Exception) { null }
                ?: return@setOnImageAvailableListener
            try {
                val now = System.currentTimeMillis()
                if (now - lastKeepMs < 400) return@setOnImageAvailableListener
                lastKeepMs = now
                val plane = image.planes[0]
                val buffer = plane.buffer
                val pixelStride = plane.pixelStride
                val rowStride = plane.rowStride
                val rowPadding = rowStride - pixelStride * image.width
                val full = Bitmap.createBitmap(
                    image.width + rowPadding / pixelStride, image.height,
                    Bitmap.Config.ARGB_8888
                )
                full.copyPixelsFromBuffer(buffer)
                val cropped = Bitmap.createBitmap(full, 0, 0, image.width, image.height)
                val out = ByteArrayOutputStream()
                cropped.compress(Bitmap.CompressFormat.JPEG, 90, out)
                ScreenFrameHolder.jpeg = out.toByteArray()
                ScreenFrameHolder.takenAtMs = now
                if (cropped !== full) cropped.recycle()
                full.recycle()
            } catch (e: Exception) {
                ScreenFrameHolder.lastError = "Frame read failed: ${e.message}"
            } finally {
                image.close()
            }
        }, handler)
        display = projection?.createVirtualDisplay(
            "dragon-learning-capture", w, h, metrics.densityDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader?.surface, null, handler
        )
    }

    private fun startForegroundNotification() {
        val channelId = "screen_capture"
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(channelId, "Screen capture", NotificationManager.IMPORTANCE_LOW)
        )
        val openIntent = PendingIntent.getActivity(
            this, 0, Intent(this, ScreenCaptureActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val snapIntent = PendingIntent.getService(
            this, 1, Intent(this, CaptureService::class.java).setAction(ACTION_SNAP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val stopIntent = PendingIntent.getService(
            this, 2, Intent(this, CaptureService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val notification = Notification.Builder(this, channelId)
            .setContentTitle("Dragon Learning — screen capture on")
            .setContentText("Watch the camera in the Tapo app, then capture a frame.")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentIntent(openIntent)
            .addAction(Notification.Action.Builder(
                android.R.drawable.ic_menu_camera, "Capture frame", snapIntent).build())
            .addAction(Notification.Action.Builder(
                android.R.drawable.ic_menu_close_clear_cancel, "Stop", stopIntent).build())
            .build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(NOTIF_ID, notification)
        }
    }

    private fun stopSession() {
        ScreenFrameHolder.sessionActive = false
        try { display?.release() } catch (e: Exception) { }
        try { reader?.close() } catch (e: Exception) { }
        try { projection?.stop() } catch (e: Exception) { }
        display = null
        reader = null
        projection = null
        thread?.quitSafely()
        thread = null
    }

    override fun onDestroy() {
        stopSession()
        super.onDestroy()
    }

    companion object {
        const val ACTION_STOP = "com.animaldetector.learning.STOP_CAPTURE"
        const val ACTION_SNAP = "com.animaldetector.learning.SNAP_CAPTURE"
        const val EXTRA_RESULT_CODE = "result_code"
        const val EXTRA_DATA = "data"
        private const val NOTIF_ID = 41
    }
}
