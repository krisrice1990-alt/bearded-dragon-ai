package com.animaldetector.learning

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import java.io.File

/** SQLite store for learning examples. DB file: learning.db in app-private storage. */
class LearningDb(context: Context) :
    SQLiteOpenHelper(context, "learning.db", null, 2) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE examples(
                id TEXT PRIMARY KEY,
                image_path TEXT NOT NULL DEFAULT '',
                captured_at TEXT NOT NULL,
                confirmed_label TEXT NOT NULL,
                behaviour_tag TEXT,
                box_x REAL, box_y REAL, box_w REAL, box_h REAL,
                border_x REAL, border_y REAL, border_w REAL, border_h REAL,
                camera_id TEXT NOT NULL,
                model_name TEXT, model_version TEXT,
                ai_prediction TEXT, ai_confidence REAL,
                verification TEXT NOT NULL DEFAULT 'unconfirmed',
                notes TEXT NOT NULL DEFAULT '',
                exported INTEGER NOT NULL DEFAULT 0,
                sync_state TEXT NOT NULL DEFAULT 'pending',
                sync_attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT
            )"""
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        if (oldVersion < 2) {
            // v0.1.6: enclosure border columns (nullable — old rows simply have none).
            for (col in listOf("border_x", "border_y", "border_w", "border_h")) {
                db.execSQL("ALTER TABLE examples ADD COLUMN $col REAL")
            }
        }
    }

    private fun toValues(e: Example): ContentValues = ContentValues().apply {
        put("id", e.id)
        put("image_path", e.imagePath)
        put("captured_at", e.capturedAt)
        put("confirmed_label", e.confirmedLabel)
        put("behaviour_tag", e.behaviourTag)
        if (e.box != null) {
            put("box_x", e.box.x.toDouble()); put("box_y", e.box.y.toDouble())
            put("box_w", e.box.w.toDouble()); put("box_h", e.box.h.toDouble())
        } else {
            putNull("box_x"); putNull("box_y"); putNull("box_w"); putNull("box_h")
        }
        if (e.border != null) {
            put("border_x", e.border.x.toDouble()); put("border_y", e.border.y.toDouble())
            put("border_w", e.border.w.toDouble()); put("border_h", e.border.h.toDouble())
        } else {
            putNull("border_x"); putNull("border_y"); putNull("border_w"); putNull("border_h")
        }
        put("camera_id", e.cameraId)
        put("model_name", e.modelName); put("model_version", e.modelVersion)
        put("ai_prediction", e.aiPrediction)
        if (e.aiConfidence != null) put("ai_confidence", e.aiConfidence.toDouble()) else putNull("ai_confidence")
        put("verification", e.verification)
        put("notes", e.notes)
        put("exported", if (e.exported) 1 else 0)
        put("sync_state", e.syncState)
        put("sync_attempts", e.syncAttempts)
        put("last_error", e.lastError)
    }

    private fun fromCursor(c: Cursor): Example {
        fun str(col: String): String? {
            val i = c.getColumnIndexOrThrow(col)
            return if (c.isNull(i)) null else c.getString(i)
        }
        fun flt(col: String): Float? {
            val i = c.getColumnIndexOrThrow(col)
            return if (c.isNull(i)) null else c.getFloat(i)
        }
        val bx = flt("box_x"); val by = flt("box_y"); val bw = flt("box_w"); val bh = flt("box_h")
        val ex = flt("border_x"); val ey = flt("border_y"); val ew = flt("border_w"); val eh = flt("border_h")
        return Example(
            id = str("id")!!,
            imagePath = str("image_path") ?: "",
            capturedAt = str("captured_at") ?: "",
            confirmedLabel = str("confirmed_label") ?: Labels.NO_DRAGON,
            behaviourTag = str("behaviour_tag"),
            box = if (bx != null && by != null && bw != null && bh != null) YoloBox(bx, by, bw, bh) else null,
            border = if (ex != null && ey != null && ew != null && eh != null) YoloBox(ex, ey, ew, eh) else null,
            cameraId = str("camera_id") ?: "camera.terrarium",
            modelName = str("model_name"), modelVersion = str("model_version"),
            aiPrediction = str("ai_prediction"), aiConfidence = flt("ai_confidence"),
            verification = str("verification") ?: Labels.UNCONFIRMED,
            notes = str("notes") ?: "",
            exported = (c.getInt(c.getColumnIndexOrThrow("exported")) != 0),
            syncState = str("sync_state") ?: Example.SYNC_PENDING,
            syncAttempts = c.getInt(c.getColumnIndexOrThrow("sync_attempts")),
            lastError = str("last_error")
        )
    }

    fun insert(e: Example) {
        writableDatabase.insertOrThrow("examples", null, toValues(e))
    }

    fun update(e: Example) {
        writableDatabase.update("examples", toValues(e), "id=?", arrayOf(e.id))
    }

    fun get(id: String): Example? =
        readableDatabase.query("examples", null, "id=?", arrayOf(id), null, null, null)
            .use { if (it.moveToFirst()) fromCursor(it) else null }

    fun delete(id: String) {
        writableDatabase.delete("examples", "id=?", arrayOf(id))
    }

    /** Library query: free-text (notes/labels) + optional exact filters; newest first. */
    fun query(
        search: String = "",
        label: String? = null,
        behaviour: String? = null,
        verification: String? = null,
        syncState: String? = null
    ): List<Example> {
        val clauses = mutableListOf<String>()
        val args = mutableListOf<String>()
        if (search.isNotBlank()) {
            clauses.add("(notes LIKE ? OR confirmed_label LIKE ? OR behaviour_tag LIKE ?)")
            val like = "%$search%"
            args.add(like); args.add(like); args.add(like)
        }
        if (label != null) { clauses.add("confirmed_label=?"); args.add(label) }
        if (behaviour != null) { clauses.add("behaviour_tag=?"); args.add(behaviour) }
        if (verification != null) { clauses.add("verification=?"); args.add(verification) }
        if (syncState != null) { clauses.add("sync_state=?"); args.add(syncState) }
        val where = if (clauses.isEmpty()) null else clauses.joinToString(" AND ")
        return readableDatabase.query(
            "examples", null, where, args.toTypedArray(), null, null, "captured_at DESC"
        ).use { c -> val out = mutableListOf<Example>(); while (c.moveToNext()) out.add(fromCursor(c)); out }
    }

    fun all(): List<Example> = query()

    /**
     * v2 send queue: user-confirmed boxed dragon lessons not yet settled
     * by the add-on's filing ack. This is also the legacy migration —
     * rows written by v0.1.x that were labelled with a box and never
     * acked ride the same queue (the sender marks them source "legacy");
     * rows already acked under v1 stay acked and are never resent.
     */
    fun pendingSync(): List<Example> =
        all().filter { QueueLogic.sendable(it) }

    fun count(): Int =
        readableDatabase.rawQuery("SELECT COUNT(*) FROM examples", null)
            .use { if (it.moveToFirst()) it.getInt(0) else 0 }

    fun pendingCount(): Int = pendingSync().size

    companion object {
        fun imagesDir(context: Context): File = File(context.filesDir, "images").apply { mkdirs() }
    }
}
