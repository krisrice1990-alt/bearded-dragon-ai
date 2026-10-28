package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView

/**
 * Teach — answer the AI (SPEC §11): the detector's uncertain
 * pictures from the enclosure camera, newest first, answerable
 * here instead of in Home Assistant. These are NOT phone photos;
 * the header says so plainly. The list is a mirror of the add-on's
 * queue — rows leave only on a tombstone or a filing ack, never
 * because a sync didn't mention them.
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

    private val changeListener: () -> Unit = { runOnUiThread { render() } }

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
        val db = TeachDb(this)
        db.orphanSweep()
        db.close()
        render()
        TeachRunner.kick(this) { render() }
    }

    override fun onPause() {
        TeachEvents.remove(changeListener)
        super.onPause()
    }

    private fun render() {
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
            }
            is TeachLogic.TapAction.Replay -> Unit // already persisted
        }
        db.close()
        TeachRunner.kickRequest(this) { render() }
        render()
    }

    /** Unseal in memory and decode a thumbnail. Null when the picture
     *  can't be opened (the row then shows its words without one). */
    private fun thumbFor(row: TeachQuestion, pairing: Pairing): ImageView? {
        val bytes = TeachPictures.unseal(pairing, row)
        if (bytes == null) return null
        val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
        return with(Ui) {
            ImageView(this@TeachListActivity).apply {
                setImageBitmap(bmp)
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(150))
                scaleType = ImageView.ScaleType.CENTER_CROP
            }
        }
    }
}
