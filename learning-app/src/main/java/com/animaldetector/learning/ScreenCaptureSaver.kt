package com.animaldetector.learning

import android.content.Context
import android.graphics.BitmapFactory
import android.widget.Toast
import java.io.File
import java.util.UUID

/**
 * Saves the newest screen-capture frame as an unconfirmed example and
 * reports the outcome honestly. All-black frames (the other app blocked
 * capture, FLAG_SECURE) are detected and REFUSED with an explanation —
 * a black rectangle is never saved as if it were a camera frame.
 * Returns a user-facing message; the caller decides how to show it.
 */
object ScreenCaptureSaver {

    fun saveLatest(context: Context): String = saveLatestRecord(context).first

    /** Same as saveLatest, but also returns the saved record (null when
     *  nothing was saved) so the caller can run the "Is this him?" ask. */
    fun saveLatestRecord(context: Context): Pair<String, Example?> {
        val bytes = ScreenFrameHolder.jpeg
            ?: return "No frame yet — give the capture a second and try again." to null
        val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
            ?: return "The captured frame couldn't be read — try again." to null
        if (BlackFrame.isAllBlack(BlackFrame.sample(bmp))) {
            bmp.recycle()
            return ("That frame is completely black — the Tapo app (or the current screen) " +
                "is blocking screen capture. Nothing was saved. Try the HA snapshot " +
                "capture on the Live screen instead.") to null
        }
        bmp.recycle()
        val id = UUID.randomUUID().toString()
        val file = File(LearningDb.imagesDir(context), "$id.jpg")
        file.writeBytes(bytes)
        val rec = Example(
            id = id,
            imagePath = file.absolutePath,
            capturedAt = IsoTime.nowIso(),
            confirmedLabel = Labels.BEARDED_DRAGON,
            cameraId = "phone_screen_capture",
            verification = Labels.UNCONFIRMED,
            notes = "Screen capture from the phone (may include on-screen controls — " +
                "fullscreen in the camera app is cleanest). Label it before syncing."
        )
        val db = LearningDb(context)
        db.insert(rec)
        db.close()
        return "Frame saved." to rec
    }

    fun saveLatestWithToast(context: Context) {
        val msg = saveLatest(context)
        Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
    }
}
