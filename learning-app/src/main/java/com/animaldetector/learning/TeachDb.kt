package com.animaldetector.learning

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import java.io.File

/**
 * One teach question as stored on the phone: the add-on's uncertain
 * frame (sealed bytes on disk), its meta, and — once Kris answers —
 * the answer itself, carried on the row exactly the way Example
 * carries lesson sync state. States are TeachState's constants.
 */
data class TeachQuestion(
    val questionId: String,
    val capturedAt: String? = null,
    val confidence: Double? = null,
    val metaJson: String? = null,
    val sealedPath: String? = null,
    val state: String = TeachState.AWAITING_META,
    val verdict: String? = null,
    val box: YoloBox? = null,
    val answeredAt: String? = null,
    val answerAttempts: Int = 0,
    val lastError: String? = null,
    val withdrawn: Boolean = false,
    val fingerprint: String = "",
    val receivedAtMs: Long = 0L,
    /** SPEC §14.4: this row is a picture the owner asked for (teach
     *  on demand), not an AI question. From the meta's one field. */
    val requested: Boolean = false
) {
    val hasMeta: Boolean get() = metaJson != null
    val hasSealed: Boolean get() = sealedPath != null
}

/**
 * SQLite store for teach questions — its OWN database (teach.db),
 * alongside (never inside) the lesson DB, so questions can never
 * leak into the lesson queue or its counts, and the pairing wipe
 * can clear teach without touching a single lesson. Pictures live
 * under filesDir/teach/: `<id>.sealed` (bytes exactly as received)
 * and a transient `<id>.jpg` plaintext working copy that exists
 * only while the Outline screen is open on the question.
 */
class TeachDb(context: Context) :
    SQLiteOpenHelper(context.applicationContext, "teach.db", null, DB_VERSION) {

    private val appContext: Context = context.applicationContext

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(CREATE_QUESTIONS_SQL)
        db.execSQL(CREATE_STATE_SQL)
    }

    /** v1 → v2 (teach on demand): the questions table gains the
     *  `requested` marker column (SPEC §14.4). teach_state is a
     *  key/value table in both versions — the request-state keys
     *  need no migration, they simply start being written. */
    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        if (oldVersion < 2) {
            for (sql in MIGRATION_1_TO_2) db.execSQL(sql)
        }
    }

    // -- rows -----------------------------------------------------------

    private fun toValues(q: TeachQuestion): ContentValues = ContentValues().apply {
        put("question_id", q.questionId)
        put("captured_at", q.capturedAt)
        if (q.confidence != null) put("confidence", q.confidence) else putNull("confidence")
        put("meta_json", q.metaJson)
        put("sealed_path", q.sealedPath)
        put("state", q.state)
        put("verdict", q.verdict)
        if (q.box != null) {
            put("box_x", q.box.x.toDouble()); put("box_y", q.box.y.toDouble())
            put("box_w", q.box.w.toDouble()); put("box_h", q.box.h.toDouble())
        } else {
            putNull("box_x"); putNull("box_y"); putNull("box_w"); putNull("box_h")
        }
        put("answered_at", q.answeredAt)
        put("answer_attempts", q.answerAttempts)
        put("last_error", q.lastError)
        put("withdrawn", if (q.withdrawn) 1 else 0)
        put("pairing_fingerprint", q.fingerprint)
        put("received_at", q.receivedAtMs)
        put("requested", if (q.requested) 1 else 0)
    }

    private fun fromCursor(c: Cursor): TeachQuestion {
        fun str(col: String): String? {
            val i = c.getColumnIndexOrThrow(col)
            return if (c.isNull(i)) null else c.getString(i)
        }
        fun dbl(col: String): Double? {
            val i = c.getColumnIndexOrThrow(col)
            return if (c.isNull(i)) null else c.getDouble(i)
        }
        fun flt(col: String): Float? = dbl(col)?.toFloat()
        val bx = flt("box_x"); val by = flt("box_y"); val bw = flt("box_w"); val bh = flt("box_h")
        return TeachQuestion(
            questionId = str("question_id")!!,
            capturedAt = str("captured_at"),
            confidence = dbl("confidence"),
            metaJson = str("meta_json"),
            sealedPath = str("sealed_path"),
            state = str("state") ?: TeachState.AWAITING_META,
            verdict = str("verdict"),
            box = if (bx != null && by != null && bw != null && bh != null) YoloBox(bx, by, bw, bh) else null,
            answeredAt = str("answered_at"),
            answerAttempts = c.getInt(c.getColumnIndexOrThrow("answer_attempts")),
            lastError = str("last_error"),
            withdrawn = c.getInt(c.getColumnIndexOrThrow("withdrawn")) != 0,
            fingerprint = str("pairing_fingerprint") ?: "",
            receivedAtMs = c.getLong(c.getColumnIndexOrThrow("received_at")),
            // Defensive: a pre-v2-shaped cursor (should not occur —
            // onUpgrade runs first) reads as an ordinary question.
            requested = c.getColumnIndex("requested").let { i -> i >= 0 && c.getInt(i) != 0 }
        )
    }

    fun get(id: String): TeachQuestion? =
        readableDatabase.query("questions", null, "question_id=?", arrayOf(id), null, null, null)
            .use { if (it.moveToFirst()) fromCursor(it) else null }

    fun all(): List<TeachQuestion> =
        readableDatabase.query("questions", null, null, null, null, null, null)
            .use { c -> val out = mutableListOf<TeachQuestion>(); while (c.moveToNext()) out.add(fromCursor(c)); out }

    fun upsert(q: TeachQuestion) {
        writableDatabase.insertWithOnConflict(
            "questions", null, toValues(q), SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun delete(id: String) {
        writableDatabase.delete("questions", "question_id=?", arrayOf(id))
        sealedFile(appContext, id).delete()
        workingCopyFile(appContext, id).delete()
    }

    // -- arrivals ---------------------------------------------------------

    /** Sealed picture bytes arrived (or re-arrived): file them and
     *  make sure a row exists. Answer states are never disturbed by
     *  a re-delivery. */
    fun saveSealed(id: String, bytes: ByteArray, fingerprint: String) {
        val file = sealedFile(appContext, id)
        file.parentFile?.mkdirs()
        file.writeBytes(bytes)
        val now = System.currentTimeMillis()
        val row = get(id)
        if (row == null) {
            upsert(TeachQuestion(
                questionId = id, sealedPath = file.absolutePath,
                state = TeachState.AWAITING_META,
                fingerprint = fingerprint, receivedAtMs = now))
        } else if (row.sealedPath == null) {
            upsert(row.copy(sealedPath = file.absolutePath, receivedAtMs = now))
        }
    }

    /** Meta arrived (the commit point): store it raw + parsed fields.
     *  A row in an answer state keeps it — the answer is what matters. */
    fun saveMeta(id: String, metaJson: String, meta: TeachContract.TeachMeta, fingerprint: String) {
        val now = System.currentTimeMillis()
        val row = get(id)
        if (row == null) {
            upsert(TeachQuestion(
                questionId = id, capturedAt = meta.capturedAt, confidence = meta.confidence,
                metaJson = metaJson, state = TeachState.AWAITING_FRAME,
                fingerprint = fingerprint, receivedAtMs = now,
                requested = meta.requested))
        } else if (row.state == TeachState.AWAITING_META ||
            row.state == TeachState.AWAITING_FRAME ||
            row.state == TeachState.UNOPENABLE) {
            upsert(row.copy(
                capturedAt = meta.capturedAt, confidence = meta.confidence,
                metaJson = metaJson, receivedAtMs = now,
                requested = meta.requested))
        }
    }

    /** A meta that failed to parse (unknown alg, bad enc block):
     *  held raw for the record, but the question can never open —
     *  it counts toward the stale-pairing signal, never displays. */
    fun saveUnparseableMeta(id: String, metaJson: String, fingerprint: String) {
        val now = System.currentTimeMillis()
        val row = get(id)
        if (row == null) {
            upsert(TeachQuestion(
                questionId = id, metaJson = metaJson, state = TeachState.UNOPENABLE,
                fingerprint = fingerprint, receivedAtMs = now))
        } else if (row.state == TeachState.AWAITING_META ||
            row.state == TeachState.AWAITING_FRAME ||
            row.state == TeachState.UNOPENABLE) {
            upsert(row.copy(metaJson = metaJson, state = TeachState.UNOPENABLE, receivedAtMs = now))
        }
    }

    /** The open attempt's verdict, applied only to pre-answer states. */
    fun markOpenResult(id: String, opened: Boolean) {
        val row = get(id) ?: return
        if (row.state != TeachState.AWAITING_META && row.state != TeachState.AWAITING_FRAME &&
            row.state != TeachState.READY && row.state != TeachState.UNOPENABLE) return
        upsert(row.copy(state = if (opened) TeachState.READY else TeachState.UNOPENABLE))
    }

    // -- answers ----------------------------------------------------------

    /** Compose (or re-compose) the answer for a question: replaces any
     *  previous un-acked answer and resets it to composed-not-published. */
    fun composeAnswer(id: String, verdict: String, box: YoloBox?, answeredAt: String) {
        val row = get(id) ?: return
        upsert(row.copy(
            state = TeachState.ANSWERED_PENDING,
            verdict = verdict, box = box, answeredAt = answeredAt, lastError = null))
    }

    fun markAnswerPublished(id: String) {
        val row = get(id) ?: return
        upsert(row.copy(
            state = TeachState.ANSWER_SENT, answerAttempts = row.answerAttempts + 1))
    }

    fun markAnswerFailed(id: String, reason: String) {
        val row = get(id) ?: return
        upsert(row.copy(state = TeachState.ANSWER_FAILED, lastError = reason))
    }

    /** Answers still owed to the add-on: composed or published-awaiting-ack
     *  (withdrawn rows included — their ack is still the resolution). */
    fun pendingAnswers(): List<TeachQuestion> = all().filter {
        it.state == TeachState.ANSWERED_PENDING || it.state == TeachState.ANSWER_SENT
    }

    /**
     * A tombstone landed. DROP_ALL removes the row + files at once.
     * KEEP_ANSWER removes the question from the list (and its files)
     * but keeps the row's published answer until its ack resolves it.
     */
    fun applyTombstone(id: String, action: TeachLogic.TombstoneAction) {
        when (action) {
            TeachLogic.TombstoneAction.DROP_ALL -> delete(id)
            TeachLogic.TombstoneAction.KEEP_ANSWER -> {
                val row = get(id) ?: return
                sealedFile(appContext, id).delete()
                workingCopyFile(appContext, id).delete()
                upsert(row.copy(withdrawn = true, sealedPath = null, metaJson = null))
            }
        }
    }

    // -- teach state (totals, sync record, note) ---------------------------

    private fun stateGet(key: String): String? =
        readableDatabase.query("teach_state", arrayOf("value"), "key=?", arrayOf(key), null, null, null)
            .use { if (it.moveToFirst()) it.getString(0) else null }

    private fun statePut(key: String, value: String?) {
        if (value == null) {
            writableDatabase.delete("teach_state", "key=?", arrayOf(key))
        } else {
            writableDatabase.insertWithOnConflict(
                "teach_state", null,
                ContentValues().apply { put("key", key); put("value", value) },
                SQLiteDatabase.CONFLICT_REPLACE)
        }
    }

    fun queueTotals(): TeachContract.TeachQueue? {
        val a = stateGet("queue_awaiting")?.toIntOrNull() ?: return null
        val p = stateGet("queue_pushed")?.toIntOrNull() ?: return null
        return TeachContract.TeachQueue(
            a, p,
            modelName = stateGet("queue_model"),
            classes = stateGet("queue_classes")
                ?.split(",")?.filter { it.isNotBlank() } ?: emptyList()
        )
    }

    fun setQueueTotals(q: TeachContract.TeachQueue) {
        statePut("queue_awaiting", q.awaiting.toString())
        statePut("queue_pushed", q.pushed.toString())
        // The optional model news rides the same state keys (the
        // pairing wipe clears every 'queue_%' key, these included).
        // Written exactly as the latest queue message stated it:
        // a message without the fields clears them — the detector
        // isn't saying, so the phone doesn't keep claiming.
        statePut("queue_model", q.modelName)
        statePut("queue_classes",
            q.classes.takeIf { it.isNotEmpty() }?.joinToString(","))
    }

    /** The waiting count the pile-up notification last posted, or
     *  -1 when none is posted (v0.4.7, TeachNotify's dedupe state —
     *  persisted so a re-post decision survives the app dying). */
    var notifyLastCount: Int
        get() = stateGet("notify_last_count")?.toIntOrNull() ?: -1
        set(v) = statePut("notify_last_count", if (v < 0) null else v.toString())

    var lastSyncAt: String?
        get() = stateGet("last_sync_at")
        set(v) = statePut("last_sync_at", v)

    var lastSyncError: String?
        get() = stateGet("last_sync_error")
        set(v) = statePut("last_sync_error", v)

    /** Plain note for the list (e.g. "That question was cleared"). */
    var note: String?
        get() = stateGet("note")
        set(v) = statePut("note", v)

    // -- teach on demand: the outstanding picture request (SPEC §14) -----
    //
    // Persisted in teach_state like everything else cross-run: the
    // app can die mid-wait and must still know a request is out.
    // Keyed on the phone's request_id; the add-on's `sent` status
    // adds the question_id of the item it produced (the link).

    fun outstandingRequest(): TeachLogic.TeachRequest? {
        val id = stateGet(KEY_REQUEST_ID) ?: return null
        val at = stateGet(KEY_REQUEST_AT_MS)?.toLongOrNull() ?: return null
        return TeachLogic.TeachRequest(id, at, stateGet(KEY_REQUEST_QUESTION_ID))
    }

    fun setOutstandingRequest(request: TeachLogic.TeachRequest) {
        statePut(KEY_REQUEST_ID, request.requestId)
        statePut(KEY_REQUEST_AT_MS, request.requestedAtMs.toString())
        statePut(KEY_REQUEST_QUESTION_ID, request.questionId)
    }

    fun clearOutstandingRequest() {
        statePut(KEY_REQUEST_ID, null)
        statePut(KEY_REQUEST_AT_MS, null)
        statePut(KEY_REQUEST_QUESTION_ID, null)
    }

    /** The last request outcome's plain words for the list screen
     *  (no picture / too soon / error / timeout). Cleared when a
     *  new request is minted. */
    var requestNote: String?
        get() = stateGet(KEY_REQUEST_NOTE)
        set(v) = statePut(KEY_REQUEST_NOTE, v)

    // -- pairing fingerprint + wipe ---------------------------------------

    fun fingerprint(): String = stateGet("pairing_fingerprint") ?: ""

    /** Bring the store under [fp]: a fingerprint CHANGE wipes every
     *  teach row + file + total first (TeachLogic.shouldWipeTeach).
     *  Returns true when a wipe happened. */
    fun syncFingerprint(fp: String): Boolean {
        val stored = fingerprint()
        val wiped = TeachLogic.shouldWipeTeach(stored, fp)
        if (wiped) wipeRowsAndFiles()
        if (stored != fp) statePut("pairing_fingerprint", fp)
        return wiped
    }

    /** clearPairing: unconditional wipe (the fingerprint resets too). */
    fun wipeAll() {
        wipeRowsAndFiles()
        statePut("pairing_fingerprint", "")
    }

    private fun wipeRowsAndFiles() {
        writableDatabase.delete("questions", null, null)
        writableDatabase.delete("teach_state", "key LIKE 'queue_%'", null)
        statePut("last_sync_at", null)
        statePut("last_sync_error", null)
        statePut("note", null)
        // Request state is pairing-bound teach data too: a wiped
        // pairing takes its outstanding request + note with it.
        clearOutstandingRequest()
        statePut(KEY_REQUEST_NOTE, null)
        teachDir(appContext).listFiles()?.forEach { it.delete() }
    }

    /** Files in teach/ that no row accounts for are deleted; plaintext
     *  working copies are transient by definition and always swept. */
    fun orphanSweep() {
        val dir = teachDir(appContext)
        val known = all().map { it.questionId }.toSet()
        dir.listFiles()?.forEach { f ->
            val stem = f.name.removeSuffix(".sealed").removeSuffix(".jpg")
            if (f.name.endsWith(".jpg") || stem !in known) f.delete()
        }
    }

    companion object {
        const val DB_VERSION = 2

        // teach_state keys for the outstanding picture request.
        const val KEY_REQUEST_ID = "request_id"
        const val KEY_REQUEST_AT_MS = "request_at_ms"
        const val KEY_REQUEST_QUESTION_ID = "request_question_id"
        const val KEY_REQUEST_NOTE = "request_note"

        /** The v2 questions shape (fresh installs create this). */
        const val CREATE_QUESTIONS_SQL =
            """CREATE TABLE questions(
                question_id TEXT PRIMARY KEY,
                captured_at TEXT,
                confidence REAL,
                meta_json TEXT,
                sealed_path TEXT,
                state TEXT NOT NULL DEFAULT 'awaiting_meta',
                verdict TEXT,
                box_x REAL, box_y REAL, box_w REAL, box_h REAL,
                answered_at TEXT,
                answer_attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                withdrawn INTEGER NOT NULL DEFAULT 0,
                pairing_fingerprint TEXT NOT NULL DEFAULT '',
                received_at INTEGER NOT NULL DEFAULT 0,
                requested INTEGER NOT NULL DEFAULT 0
            )"""

        /** The shipped v1 questions shape — kept so the migration
         *  test can build a genuine v1 fixture. */
        const val CREATE_QUESTIONS_V1_SQL =
            """CREATE TABLE questions(
                question_id TEXT PRIMARY KEY,
                captured_at TEXT,
                confidence REAL,
                meta_json TEXT,
                sealed_path TEXT,
                state TEXT NOT NULL DEFAULT 'awaiting_meta',
                verdict TEXT,
                box_x REAL, box_y REAL, box_w REAL, box_h REAL,
                answered_at TEXT,
                answer_attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                withdrawn INTEGER NOT NULL DEFAULT 0,
                pairing_fingerprint TEXT NOT NULL DEFAULT '',
                received_at INTEGER NOT NULL DEFAULT 0
            )"""

        const val CREATE_STATE_SQL =
            "CREATE TABLE teach_state(key TEXT PRIMARY KEY, value TEXT)"

        /** v1 → v2: exactly one additive column; rows are untouched. */
        val MIGRATION_1_TO_2: List<String> = listOf(
            "ALTER TABLE questions ADD COLUMN requested INTEGER NOT NULL DEFAULT 0")

        fun teachDir(context: Context): File =
            File(context.filesDir, "teach").apply { mkdirs() }

        fun sealedFile(context: Context, questionId: String): File =
            File(teachDir(context), "$questionId.sealed")

        /** The transient plaintext copy Outline draws on. Created late,
         *  deleted as soon as the answer is composed or abandoned. */
        fun workingCopyFile(context: Context, questionId: String): File =
            File(teachDir(context), "$questionId.jpg")
    }
}
