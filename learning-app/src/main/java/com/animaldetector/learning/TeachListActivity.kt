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
    private lateinit var summaryText: TextView
    private lateinit var noteBanner: TextView
    private lateinit var staleBanner: TextView
    private lateinit var listCol: LinearLayout

    private val changeListener: () -> Unit = { runOnUiThread { render() } }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Teach — answer the AI"))
            col.addView(text(
                "These are the AI's uncertain pictures from the enclosure " +
                    "camera — not phone photos. When the AI spots something " +
                    "but isn't sure it's your pet, it asks here. Your answers " +
                    "teach it, the same as answering in Home Assistant.",
                13.5f, Ui.DIM))
            summaryText = text("")
            col.addView(summaryText)
            noteBanner = banner("", Ui.BLUE)
            noteBanner.visibility = View.GONE
            col.addView(noteBanner)
            staleBanner = banner(
                "These questions won't open — the connection may have " +
                    "changed. Connect again from Home Assistant.", Ui.WARN)
            staleBanner.visibility = View.GONE
            col.addView(staleBanner)
            col.addView(primaryButton("Check now") {
                TeachRunner.kick(this@TeachListActivity) { render() }
            })
            listCol = LinearLayout(this@TeachListActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            col.addView(listCol)
            setContentView(scroll)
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
                staleBanner.visibility = View.GONE
                listCol.addView(bigButton("Connect to Home Assistant") {
                    startActivity(Intent(this@TeachListActivity, ConnectActivity::class.java))
                })
                return
            }
            val db = TeachDb(this@TeachListActivity)
            val rows = db.all().filter { !it.withdrawn }
            val totals = db.queueTotals()
            val lastError = db.lastSyncError
            val lastSync = db.lastSyncAt
            val note = db.note
            db.close()

            val displayable = TeachLogic.sortNewestFirst(
                rows.filter { TeachLogic.isDisplayable(it.state) },
                { it.capturedAt }, { it.questionId })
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
                    lastSync != null -> append("\nLast checked: $lastSync")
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

            for (row in displayable) {
                val cardRow = card()
                thumbFor(row, pairing)?.let { cardRow.addView(it) }
                val stateLabel = TeachLogic.answerStateLabel(row.state, row.lastError)
                cardRow.addView(text(
                    "${TeachLogic.displayTime(row.capturedAt)}\n" +
                        TeachLogic.confidenceText(row.confidence, pairing.petDisplay()) +
                        (stateLabel?.let { "\n$it" } ?: ""),
                    14f))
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
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(160))
                scaleType = ImageView.ScaleType.FIT_CENTER
            }
        }
    }
}
