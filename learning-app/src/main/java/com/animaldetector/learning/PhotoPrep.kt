package com.animaldetector.learning

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream

/**
 * Turns a full-res camera photo into the send copy (DESIGN.md §1):
 * EXIF rotation applied, long side downscaled to <=1920 px, JPEG
 * quality walked down the ladder until the copy is <=1 MB. The sizing
 * rules live in SendSizing (pure, tested); this file is the Android
 * bitmap work. Also provides the downsampled decode the outline and
 * queue screens draw with (same EXIF handling, so the box the user
 * draws is the box that gets sent).
 */
object PhotoPrep {

    /** Decode for display: EXIF-rotated, sampled so neither side is far
     *  beyond [maxDim] px. Null when the file isn't a readable image. */
    fun decodeForDisplay(file: File, maxDim: Int = 2048): Bitmap? {
        if (!file.isFile) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (bounds.outWidth / (sample * 2) >= maxDim || bounds.outHeight / (sample * 2) >= maxDim) {
            sample *= 2
        }
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        val bmp = BitmapFactory.decodeFile(file.absolutePath, opts) ?: return null
        return applyExifRotation(file, bmp)
    }

    private fun applyExifRotation(file: File, bmp: Bitmap): Bitmap {
        val orientation = try {
            ExifInterface(file.absolutePath).getAttributeInt(
                ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
        } catch (e: Exception) {
            ExifInterface.ORIENTATION_NORMAL
        }
        val matrix = Matrix()
        when (orientation) {
            ExifInterface.ORIENTATION_ROTATE_90 -> matrix.postRotate(90f)
            ExifInterface.ORIENTATION_ROTATE_180 -> matrix.postRotate(180f)
            ExifInterface.ORIENTATION_ROTATE_270 -> matrix.postRotate(270f)
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> matrix.postScale(-1f, 1f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> matrix.postScale(1f, -1f)
            else -> return bmp
        }
        val rotated = Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height, matrix, true)
        if (rotated !== bmp) bmp.recycle()
        return rotated
    }

    /**
     * Write the send copy of [src] to [dest]: rotated, downscaled per
     * SendSizing.targetSize, compressed until it fits MAX_BYTES (final
     * resort: shrink by 25% steps at the lowest quality). Returns true
     * when the copy on disk fits the wire cap.
     */
    fun writeSendCopy(src: File, dest: File): Boolean {
        // Decode capped at 4096 px (aspect preserved) so a huge sensor
        // photo can't exhaust memory; targetSize scales down from there.
        val full = decodeForDisplay(src, 4096) ?: return false
        val (tw, th) = SendSizing.targetSize(full.width, full.height)
        var working = if (tw == full.width && th == full.height) full
            else Bitmap.createScaledBitmap(full, tw, th, true)
        if (working !== full) full.recycle()
        try {
            for (quality in SendSizing.QUALITY_LADDER) {
                val bytes = compress(working, quality)
                if (SendSizing.fits(bytes.size)) {
                    dest.parentFile?.mkdirs()
                    FileOutputStream(dest).use { it.write(bytes) }
                    return true
                }
            }
            // Still too big: shrink and retry at the lowest quality.
            repeat(3) {
                val nw = (working.width * 0.75).toInt().coerceAtLeast(320)
                val nh = (working.height * 0.75).toInt().coerceAtLeast(320)
                val smaller = Bitmap.createScaledBitmap(working, nw, nh, true)
                if (smaller !== working) working.recycle()
                working = smaller
                val bytes = compress(working, SendSizing.QUALITY_LADDER.last())
                if (SendSizing.fits(bytes.size)) {
                    dest.parentFile?.mkdirs()
                    FileOutputStream(dest).use { it.write(bytes) }
                    return true
                }
            }
            // Give up honestly: write the smallest attempt; the sender's
            // SendSizing.fileFits guard refuses it with a plain reason.
            val bytes = compress(working, SendSizing.QUALITY_LADDER.last())
            dest.parentFile?.mkdirs()
            FileOutputStream(dest).use { it.write(bytes) }
            return false
        } finally {
            working.recycle()
        }
    }

    private fun compress(bmp: Bitmap, quality: Int): ByteArray {
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, quality, out)
        return out.toByteArray()
    }
}
