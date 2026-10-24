package com.animaldetector.learning

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

/**
 * Dataset export + full backup/restore.
 * Dataset zip: images/ + labels/ (YOLO; bearded_dragon -> class 0 line,
 * no_dragon -> EMPTY label file) + data.yaml + classes.txt + metadata.csv.
 * Uncertain (behaviour) / unconfirmed (verification) records are excluded
 * unless includeUnverified is set.
 * Backup zip: dataset layout PLUS learning.db + BACKUP_README.txt.
 * Credentials are never exported: settings live in SharedPreferences,
 * which no export reads.
 */
object Exporter {

    fun classesTxt(): String = "bearded_dragon\n"

    fun dataYaml(): String =
        "train: train/images\nval: valid/images\ntest: test/images\n\nnames:\n  0: bearded_dragon\n"

    private fun csvCell(s: String?): String {
        val v = s ?: ""
        return if (v.contains(',') || v.contains('"') || v.contains('\n'))
            "\"" + v.replace("\"", "\"\"") + "\"" else v
    }

    fun metadataCsv(records: List<Example>): String = buildString {
        append("event_id,image,captured_at,confirmed_label,behaviour_tag,box_x,box_y,box_w,box_h," +
            "border_x,border_y,border_w,border_h," +
            "camera_id,model_name,model_version,ai_prediction,ai_confidence,verification,notes\n")
        for (e in records) {
            val img = File(e.imagePath).name
            val row = listOf(
                e.id, img, e.capturedAt, e.confirmedLabel, e.behaviourTag ?: "",
                e.box?.x?.toString() ?: "", e.box?.y?.toString() ?: "",
                e.box?.w?.toString() ?: "", e.box?.h?.toString() ?: "",
                e.border?.x?.toString() ?: "", e.border?.y?.toString() ?: "",
                e.border?.w?.toString() ?: "", e.border?.h?.toString() ?: "",
                e.cameraId, e.modelName ?: "", e.modelVersion ?: "",
                e.aiPrediction ?: "", e.aiConfidence?.toString() ?: "",
                e.verification, e.notes
            )
            append(row.joinToString(",") { csvCell(it) }).append("\n")
        }
    }

    /** Records in a dataset export: verified only by default, newest first as stored. */
    fun exportable(records: List<Example>, includeUnverified: Boolean): List<Example> =
        if (includeUnverified) records else records.filter {
            Labels.isVerified(it.verification) && it.behaviourTag != "uncertain"
        }

    fun exportDataset(context: Context, records: List<Example>, includeUnverified: Boolean, dest: File): File {
        val included = exportable(records, includeUnverified)
        ZipOutputStream(FileOutputStream(dest).buffered()).use { zip ->
            fun addBytes(name: String, bytes: ByteArray) {
                zip.putNextEntry(ZipEntry(name)); zip.write(bytes); zip.closeEntry()
            }
            fun addFile(file: File, name: String) {
                zip.putNextEntry(ZipEntry(name))
                file.inputStream().buffered().use { it.copyTo(zip) }
                zip.closeEntry()
            }
            for (e in included) {
                val img = File(e.imagePath)
                if (!img.exists()) continue
                // Enclosure border (v0.1.6): when one is drawn, the training
                // image is cropped to it (phone UI / room outside the tank
                // never reaches training) and the dragon box is re-expressed
                // in the cropped frame. If cropping would push the dragon
                // box out entirely, the original uncropped image is kept —
                // a labelled positive is never silently turned negative.
                var yoloBox = e.box
                var croppedBytes: ByteArray? = null
                val border = e.border
                if (border != null && border.isValid()) {
                    val rel = e.box?.relativeTo(border)
                    if (e.box == null || rel != null) {
                        val bmp = BitmapFactory.decodeFile(img.absolutePath)
                        if (bmp != null) {
                            val px = (border.x * bmp.width).toInt().coerceIn(0, bmp.width - 1)
                            val py = (border.y * bmp.height).toInt().coerceIn(0, bmp.height - 1)
                            val pw = (border.w * bmp.width).toInt().coerceIn(1, bmp.width - px)
                            val ph = (border.h * bmp.height).toInt().coerceIn(1, bmp.height - py)
                            val crop = Bitmap.createBitmap(bmp, px, py, pw, ph)
                            val out = ByteArrayOutputStream()
                            crop.compress(Bitmap.CompressFormat.JPEG, 92, out)
                            croppedBytes = out.toByteArray()
                            yoloBox = rel
                            crop.recycle()
                            bmp.recycle()
                        }
                    }
                }
                if (croppedBytes != null) addBytes("images/${img.name}", croppedBytes)
                else addFile(img, "images/${img.name}")
                val yolo = if (e.confirmedLabel == Labels.BEARDED_DRAGON && yoloBox != null)
                    yoloBox.toYoloLine(0) + "\n" else ""
                addBytes("labels/${img.nameWithoutExtension}.txt", yolo.toByteArray(Charsets.UTF_8))
            }
            addBytes("data.yaml", dataYaml().toByteArray(Charsets.UTF_8))
            addBytes("classes.txt", classesTxt().toByteArray(Charsets.UTF_8))
            addBytes("metadata.csv", metadataCsv(included).toByteArray(Charsets.UTF_8))
        }
        return dest
    }

    fun exportBackup(context: Context, db: LearningDb, records: List<Example>, dest: File): File {
        // Dataset part first (all records, verified or not — a backup is a backup).
        exportDataset(context, records, includeUnverified = true, dest = dest)
        val dbFile = context.getDatabasePath("learning.db")
        // Rebuild as a single zip containing both dataset entries and the db:
        val tmp = File(dest.parentFile, dest.name + ".tmp")
        exportDataset(context, records, includeUnverified = true, dest = tmp)
        ZipOutputStream(FileOutputStream(dest).buffered()).use { zip ->
            ZipInputStream(tmp.inputStream().buffered()).use { zin ->
                var entry = zin.nextEntry
                while (entry != null) {
                    zip.putNextEntry(ZipEntry(entry.name))
                    zin.copyTo(zip)
                    zip.closeEntry()
                    entry = zin.nextEntry
                }
            }
            if (dbFile.exists()) {
                zip.putNextEntry(ZipEntry("learning.db"))
                dbFile.inputStream().buffered().use { it.copyTo(zip) }
                zip.closeEntry()
            }
            zip.putNextEntry(ZipEntry("BACKUP_README.txt"))
            zip.write(
                ("Dragon Learning backup.\n" +
                    "Contains: images/, labels/, data.yaml, classes.txt, metadata.csv, learning.db\n" +
                    "Restore: Settings -> Restore backup, pick this zip. The current database and\n" +
                    "images are REPLACED. Settings and passwords are NOT in this file.\n")
                    .toByteArray(Charsets.UTF_8)
            )
            zip.closeEntry()
        }
        tmp.delete()
        return dest
    }

    /**
     * Basic restore: replace learning.db + images/ from a backup zip.
     * Caller must close/reopen the DB around this (we close it here via a
     * fresh helper after replacing). Returns number of images restored.
     */
    fun restoreBackup(context: Context, zipFile: File): Int {
        val imagesDir = LearningDb.imagesDir(context)
        var images = 0
        var dbBytes: ByteArray? = null
        ZipInputStream(zipFile.inputStream().buffered()).use { zin ->
            var entry = zin.nextEntry
            while (entry != null) {
                when {
                    entry.name == "learning.db" -> dbBytes = zin.readBytes()
                    entry.name.startsWith("images/") && !entry.isDirectory -> {
                        val name = File(entry.name).name
                        if (name.isNotEmpty()) {
                            File(imagesDir, name).outputStream().buffered().use { zin.copyTo(it) }
                            images++
                        }
                    }
                    else -> zin.readBytes() // discard dataset extras
                }
                entry = zin.nextEntry
            }
        }
        if (dbBytes == null) throw IllegalStateException("backup zip has no learning.db")
        // Replace the database file (and stale WAL/SHM companions).
        val dbFile = context.getDatabasePath("learning.db")
        dbFile.parentFile?.mkdirs()
        File(dbFile.path + "-wal").delete()
        File(dbFile.path + "-shm").delete()
        dbFile.outputStream().buffered().use { it.write(dbBytes) }
        return images
    }
}
