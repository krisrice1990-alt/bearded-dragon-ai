package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import kotlin.concurrent.thread

/**
 * Teach — answer the AI (SPEC §11): the detector's uncertain
 * pictures from the enclosure camera, newest first, answerable
 * here instead of in Home Assistant. These are NOT phone photos;
 * the header says so plainly. The list is a mirror of the add-on's
 * queue — rows leave only on a tombstone or a filing ack, never
 * because a sync didn't mention them.
 *
 * v0.4.3: photo capture also lives here now (moved from Home) —
 * "Take a photo" / "Use a saved picture" above the request button,
 * feeding the same Outline lesson flow as before.
 */
class TeachListActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var tabs: Ui.TabRoot
    private lateinit var summaryText: TextView
    private lateinit var noteBanner: TextView
    private lateinit var requestBanner: TextView
    private lateinit var staleBanner: TextView
    private lateinit var requestButton: android.widget.Button
    private lateinit var listCol: LinearLayout

    private var pendingPhotoFile: File? = null
    private var pendingPhotoId: String? = null

    // v0.4.5 freeze fix: a sync run pings TeachEvents once per
    // message it handles, and each ping used to rebuild this whole
    // list ON THE SPOT — with a long queue that kept the screen's
    // thread busy re-decoding pictures until Android called the
    // app unresponsive. Pings now coalesce: they (re)arm one
    // delayed render, so a burst of messages costs one rebuild.
    private val renderHandler = Handler(Looper.getMainLooper())
    private val pendingRender = Runnable { render() }
    private val changeListener: () -> Unit = {
        renderHandler.removeCallbacks(pendingRender)
        renderHandler.postDelayed(pendingRender, RENDER_COALESCE_MS)
    }

    // Thumbnails, decoded OFF the screen's thread and kept: a row's
    // picture is unsealed + decoded once per question, not once per
    // render. renderGen stamps each rebuild so a decode finishing
    // after a newer rebuild never writes into a stale row.
    private val thumbCache = ConcurrentHashMap<String, Bitmap>()
    private val thumbInFlight = ConcurrentHashMap.newKeySet<String>()
    @Volatile private var renderGen = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            tabs = tabRoot(Ui.Tab.TEACH)
            val col = tabs.column
            col.addView(title("Teach — answer the AI"))
            col.addView(text(
                "These are the AI's uncertain pictures from the enclosure " +
                    "camera — not phone photos. When the AI spots something " +
                    "but isn't sure it's your pet, it asks here. Your answers " +
                    "teach it, the same as answering in Home Assistant.",
                13.5f, Ui.DIM))
            summaryText = text("")
            col.addView(summaryText)
            noteBanner = banner("", Ui.AMBER)
            noteBanner.visibility = View.GONE
            col.addView(noteBanner)
            requestBanner = banner("", Ui.AMBER)
            requestBanner.visibility = View.GONE
            col.addView(requestBanner)
            staleBanner = banner(
                "These questions won't open — the connection may have " +
                    "changed. Connect again from Home Assistant.", Ui.WARN)
            staleBanner.visibility = View.GONE
            col.addView(staleBanner)
            // Photo lessons (moved from Home in v0.4.3): take a
            // photo of the pet, or use a saved picture — both open
            // the same Outline screen a camera photo always has.
            val pairing = settings.pairing()
            col.addView(primaryButton(
                "Take a photo of ${pairing?.petDisplay() ?: "your pet"}",
                iconRes("ic_camera")) { takePhoto() })
            col.addView(secondaryButton(
                "Use a saved picture", iconRes = iconRes("ic_images")) { pickSavedPhoto() })
            // Teach on demand (SPEC §14): ask the detector for its
            // camera's current picture — works with an empty queue.
            requestButton = primaryButton(
                "Teach from the detector's camera", iconRes("ic_camera")) {
                onRequestTap()
            }
            col.addView(requestButton)
            col.addView(secondaryButton("Check now", iconRes = iconRes("ic_refresh")) {
                TeachRunner.kick(this@TeachListActivity) { render() }
            })
            listCol = LinearLayout(this@TeachListActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            col.addView(listCol)
            setContentView(tabs.root)
        }
    }

    override fun onResume() {
        super.onResume()
        TeachEvents.add(changeListener)
        // v0.4.7: opening the list answers the pile-up notification —
        // it has done its job. If the pile is still there when the
        // next check finishes, the count-change rule decides anew.
        TeachNotifier.clear(this)
        val db = TeachDb(this)
        db.orphanSweep()
        db.close()
        render()
        TeachRunner.kick(this) { render() }
    }

    override fun onPause() {
        TeachEvents.remove(changeListener)
        renderHandler.removeCallbacks(pendingRender)
        super.onPause()
    }

    private fun render() {
        renderGen++
        val pairing = settings.pairing()
        with(Ui) {
            listCol.removeAllViews()
            if (pairing == null) {
                summaryText.text = "Not connected yet — open Home Assistant, open the " +
                    "detector, and tap “Connect the Dragon Learner app”. Then the " +
                    "AI's questions will arrive here."
                noteBanner.visibility = View.GONE
                requestBanner.visibility = View.GONE
                staleBanner.visibility = View.GONE
                requestButton.visibility = View.GONE
                listCol.addView(bigButton("Connect to Home Assistant") {
                    startActivity(Intent(this@TeachListActivity, ConnectActivity::class.java))
                })
                return
            }
            val db = TeachDb(this@TeachListActivity)
            // Lazy request-deadline expiry, observed by the render:
            // an unresolved request past 90 s retires here with its
            // plain timeout note, exactly as a session would do it.
            val outstandingNow = db.outstandingRequest()
            if (outstandingNow != null &&
                TeachLogic.requestPhase(outstandingNow, System.currentTimeMillis()) ==
                TeachLogic.RequestPhase.EXPIRED) {
                db.clearOutstandingRequest()
                db.requestNote = TeachLogic.REQUEST_TIMEOUT_NOTE
            }
            val waiting = TeachLogic.isRequestWaiting(
                db.outstandingRequest(), System.currentTimeMillis())
            val requestNote = db.requestNote
            val rows = db.all().filter { !it.withdrawn }
            val totals = db.queueTotals()
            val lastError = db.lastSyncError
            val lastSync = db.lastSyncAt
            val note = db.note
            db.close()

            // The request button: locked in its waiting state while
            // a request is outstanding (one at a time, no spamming).
            requestButton.visibility = View.VISIBLE
            requestButton.isEnabled = !waiting
            requestButton.alpha = if (waiting) 0.45f else 1f
            requestButton.text = if (waiting) {
                "Waiting for the detector's picture…"
            } else {
                "Teach from the detector's camera"
            }
            if (requestNote != null) {
                requestBanner.text = requestNote
                requestBanner.visibility = View.VISIBLE
            } else {
                requestBanner.visibility = View.GONE
            }

            val displayable = TeachLogic.sortInboxRows(
                rows.filter { TeachLogic.isDisplayable(it.state) },
                { it.requested }, { it.state }, { it.capturedAt }, { it.questionId })
            val openable = rows.count {
                it.state == TeachState.READY || TeachLogic.answerStateOf(it.state) != null
            }
            val unopenable = rows.count { it.state == TeachState.UNOPENABLE }

            summaryText.text = buildString {
                val totalsLine = totals?.let {
                    TeachLogic.queueTotalsLine(it.awaiting, it.pushed)
                        ?: if (it.awaiting > 0) "${it.awaiting} waiting" else null
                }
                if (totalsLine != null) append(totalsLine)
                when {
                    lastError != null ->
                        append("\nCouldn't reach the detector — showing the last questions we got.")
                    lastSync != null -> append("\nLast checked: ${HumanTime.format(lastSync)}")
                }
                if (displayable.isEmpty() && totals == null)
                    append("\nNo questions yet — checking brings them here.")
                else if (displayable.isEmpty())
                    append("\nNo questions right now — the AI is sure about everything it saw.")
            }

            if (note != null) {
                noteBanner.text = note
                noteBanner.visibility = View.VISIBLE
            } else {
                noteBanner.visibility = View.GONE
            }
            staleBanner.visibility =
                if (TeachLogic.stalePairingSuspected(openable, unopenable)) View.VISIBLE
                else View.GONE

            // Tab badges: teach = READY rows (same count as Home's
            // chip); lessons = the send queue's waiting count.
            val ldb = LearningDb(this@TeachListActivity)
            val lessonWaiting = QueueLogic.waitingCount(ldb.all())
            ldb.close()
            if (::tabs.isInitialized) {
                tabs.updateBadges(
                    rows.count { it.state == TeachState.READY }, lessonWaiting)
            }
            for (row in displayable) {
                val cardRow = card()
                cardRow.clipToOutline = true
                cardRow.outlineProvider = roundOutline(20)
                thumbFor(row, pairing)?.let { cardRow.addView(it) }
                val stateLabel = TeachLogic.answerStateLabel(row.state, row.lastError)
                // A requested row is not an AI question: its own
                // honest words, never the confidence line.
                if (row.requested) {
                    cardRow.addView(semiText(TeachLogic.requestedTitle(), 15f))
                    cardRow.addView(text(
                        TeachLogic.requestedSubtitle(row.capturedAt), 13.5f, Ui.DIM))
                } else {
                    cardRow.addView(semiText(TeachLogic.displayTime(row.capturedAt), 15f))
                    cardRow.addView(text(
                        TeachLogic.confidenceText(row.confidence, pairing.petDisplay()),
                        13.5f, Ui.DIM))
                }
                // v0.4.7: on an answered row, the user's own answer
                // sits beside the AI's confidence — what the AI
                // thought vs what the owner said, at a glance.
                val answerSummary = if (!row.requested) {
                    TeachLogic.answerSummary(row.verdict, pairing.petDisplay())
                } else null
                if (answerSummary != null) {
                    cardRow.addView(text(answerSummary, 13.5f, Ui.PRIMARY))
                }
                if (stateLabel != null) {
                    val chipRow = LinearLayout(this@TeachListActivity).apply {
                        orientation = LinearLayout.HORIZONTAL
                        setPadding(0, dp(6), 0, 0)
                    }
                    chipRow.addView(chip(
                        stateLabel,
                        if (row.state == TeachState.ANSWER_FAILED) Ui.ERROR else Ui.AMBER))
                    cardRow.addView(chipRow)
                }
                cardRow.isClickable = true
                cardRow.setOnClickListener {
                    startActivity(Intent(
                        this@TeachListActivity, TeachQuestionActivity::class.java).apply {
                        putExtra(TeachQuestionActivity.EXTRA_QUESTION_ID, row.questionId)
                    })
                }
                listCol.addView(cardRow)
            }
        }
    }

    /**
     * The picture-request tap. The outstanding request is persisted
     * BEFORE any session runs ( TeachLogic.requestTap decides mint
     * vs replay): a fresh tap mints the id and stamps the wait; a
     * tap while one is outstanding can only re-kick the session that
     * replays it — never a second request. The request session then
     * publishes (or replays) it on the paired connection.
     */
    private fun onRequestTap() {
        if (settings.pairing() == null) return
        val db = TeachDb(this)
        val now = System.currentTimeMillis()
        val prior = db.outstandingRequest()
        when (val action = TeachLogic.requestTap(prior, now, TeachContract.newRequestId())) {
            is TeachLogic.TapAction.Mint -> {
                // A mint over an expired predecessor leaves that
                // request's timeout note standing; a mint from idle
                // clears the last outcome's words for the fresh wait.
                db.requestNote = if (prior != null) {
                    TeachLogic.REQUEST_TIMEOUT_NOTE
                } else {
                    null
                }
                db.setOutstandingRequest(action.request)
                AppLog.log("teach", "picture requested from the detector")
            }
            is TeachLogic.TapAction.Replay -> Unit // already persisted
        }
        db.close()
        TeachRunner.kickRequest(this) { render() }
        render()
    }

    // -- Photo capture (moved from MainActivity in v0.4.3, verbatim
    //    apart from the error surface: the plain lines land on this
    //    screen's note banner instead of Home's status line) -------

    // Camera and picker results come back through onActivityResult:
    // the AndroidX Activity Result API is off-limits in this app.
    @Deprecated("framework pattern (no AndroidX in this app)")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        when (requestCode) {
            REQ_CAMERA -> onCameraResult(resultCode)
            REQ_PICK -> onPickResult(resultCode, data)
        }
    }

    private fun showPhotoNote(line: String) {
        noteBanner.text = line
        noteBanner.visibility = View.VISIBLE
    }

    private fun onCameraResult(resultCode: Int) {
        val file = pendingPhotoFile
        val id = pendingPhotoId
        pendingPhotoFile = null; pendingPhotoId = null
        if (resultCode != RESULT_OK || file == null || id == null) {
            file?.delete()
            return
        }
        if (!file.isFile || file.length() == 0L) {
            file.delete()
            showPhotoNote("The camera didn't give us a photo — try again.")
            return
        }
        openOutline(file, id)
    }

    /**
     * A saved picture joins the flow here: copy its bytes into the
     * app's own photos dir under a fresh event id (the same place +
     * name the camera path uses), prove it decodes as an image, then
     * open the same Outline screen. Cancel = stay quietly; an
     * unreadable pick = one plain message, nothing queued.
     */
    private fun onPickResult(resultCode: Int, data: Intent?) {
        val uri = data?.data
        if (PickedPhoto.route(resultCode == RESULT_OK, uri != null) != PickedPhoto.Route.IMPORT) {
            return
        }
        val id = UUID.randomUUID().toString()
        val dir = File(filesDir, "photos").apply { mkdirs() }
        val file = File(dir, "$id.jpg")
        thread {
            var copied = 0L
            try {
                val input = contentResolver.openInputStream(uri!!)
                if (input != null) copied = PickedPhoto.copyTo(input, file)
            } catch (e: Exception) {
                copied = 0L
            }
            var decodable = false
            if (copied > 0L) {
                val bmp = PhotoPrep.decodeForDisplay(file)
                decodable = bmp != null
                bmp?.recycle()
            }
            val accept = PickedPhoto.accept(copied, decodable)
            runOnUiThread {
                if (accept == PickedPhoto.Accept.OK) {
                    openOutline(file, id)
                } else {
                    file.delete()
                    showPhotoNote(
                        "That file couldn't be read as a picture — pick another one.")
                }
            }
        }
    }

    /** The one door into Outline, shared by camera and saved pictures. */
    private fun openOutline(file: File, id: String) {
        startActivity(Intent(this, OutlineActivity::class.java).apply {
            putExtra(OutlineActivity.EXTRA_PHOTO_PATH, file.absolutePath)
            putExtra(OutlineActivity.EXTRA_EVENT_ID, id)
        })
    }

    private fun takePhoto() {
        val id = UUID.randomUUID().toString()
        val dir = File(filesDir, "photos").apply { mkdirs() }
        val file = File(dir, "$id.jpg")
        pendingPhotoFile = file
        pendingPhotoId = id
        val intent = Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
            putExtra(MediaStore.EXTRA_OUTPUT, ApkProvider.photoUriFor(file))
            addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, REQ_CAMERA)
        } catch (e: Exception) {
            pendingPhotoFile = null; pendingPhotoId = null
            showPhotoNote("No camera app answered — Android couldn't open the camera.")
        }
    }

    /**
     * Open the SYSTEM photo picker — the Android 13+ photo picker
     * (MediaStore.ACTION_PICK_IMAGES, the same one the AndroidX
     * PickVisualMedia contract launches; this app is framework-only),
     * with the system GET_CONTENT picker as the older-device
     * fallback. The picker grants read access to the one picked item,
     * so no storage permission is needed or asked for.
     */
    private fun pickSavedPhoto() {
        val intent = when (PickedPhoto.pickerKind(Build.VERSION.SDK_INT)) {
            PickedPhoto.PickerKind.PHOTO_PICKER ->
                Intent(MediaStore.ACTION_PICK_IMAGES).apply { type = "image/*" }
            PickedPhoto.PickerKind.GET_CONTENT ->
                Intent(Intent.ACTION_GET_CONTENT).apply {
                    type = "image/*"
                    addCategory(Intent.CATEGORY_OPENABLE)
                }
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, REQ_PICK)
        } catch (e: Exception) {
            showPhotoNote("No photo picker answered — Android couldn't open one.")
        }
    }

    /** A row's thumbnail (v0.4.5: decoded off the screen's thread
     *  and cached — see the fields at the top of this class). The
     *  view starts GONE and appears when its picture is ready; a
     *  picture that can't be opened leaves it GONE, so the row
     *  shows its words alone, exactly as a failed decode did when
     *  this ran inline. */
    private fun thumbFor(row: TeachQuestion, pairing: Pairing): ImageView? {
        val key = row.questionId
        val view = with(Ui) {
            ImageView(this@TeachListActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(150))
                scaleType = ImageView.ScaleType.CENTER_CROP
                visibility = View.GONE
            }
        }
        val cached = thumbCache[key]
        if (cached != null) {
            view.setImageBitmap(cached)
            view.visibility = View.VISIBLE
            return view
        }
        if (thumbInFlight.add(key)) {
            val gen = renderGen
            thread {
                val bmp = decodeThumb(pairing, row)
                thumbInFlight.remove(key)
                if (bmp != null) {
                    if (thumbCache.size > THUMB_CACHE_MAX) thumbCache.clear()
                    thumbCache[key] = bmp
                    runOnUiThread {
                        if (gen == renderGen) {
                            view.setImageBitmap(bmp)
                            view.visibility = View.VISIBLE
                        }
                    }
                }
            }
        }
        return view
    }

    /** Unseal in memory and decode a thumbnail, sampled down to
     *  card size — the sealed view copy is up to 960 px wide, and
     *  the card shows it at 150 dp tall. Null when the picture
     *  can't be opened. Runs on a background thread only. */
    private fun decodeThumb(pairing: Pairing, row: TeachQuestion): Bitmap? {
        val bytes = TeachPictures.unseal(pairing, row) ?: return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        if (bounds.outWidth <= 0) return null
        var sample = 1
        while (bounds.outWidth / (sample * 2) >= THUMB_TARGET_WIDTH) sample *= 2
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
    }

    companion object {
        private const val REQ_CAMERA = 1001
        private const val REQ_PICK = 1002
        private const val RENDER_COALESCE_MS = 300L
        private const val THUMB_CACHE_MAX = 30
        private const val THUMB_TARGET_WIDTH = 720
    }
}
