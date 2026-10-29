package com.animaldetector.learning

import android.app.Activity
import android.os.Bundle
import android.widget.LinearLayout
import android.widget.TextView

/**
 * Progress (REDESIGN-DESIGN.md §B.6): stat tiles over the counts
 * this phone truthfully has — live counts from its own queues, via
 * ProgressLogic. NO ring (the mockup's 12/20 is a quota; no quota or
 * lifetime total exists, and filed rows age out at 7 days, so any
 * fraction would mislead), NO Recent Activity (there is no event
 * log). Read-only: nothing here sends, deletes or answers — the
 * aged-out-acked cleanup in render() is the same one Home and the
 * queue already perform, so all screens agree.
 */
class ProgressActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var tabs: Ui.TabRoot
    private lateinit var lessonsTiles: LinearLayout
    private lateinit var teachTiles: LinearLayout
    private lateinit var lookingText: TextView
    private lateinit var connText: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            tabs = tabRoot(Ui.Tab.PROGRESS)
            val col = tabs.column
            col.addView(title("Progress"))
            col.addView(subtitle(
                "What this phone has sent to the detector — live counts " +
                    "from this phone's own queues."))
            val lessonsCard = card()
            lessonsCard.addView(cardTitle("Lessons"))
            lessonsTiles = LinearLayout(this@ProgressActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            lessonsCard.addView(lessonsTiles)
            lessonsCard.addView(text(
                "“Filed” counts lessons the detector confirmed. This phone " +
                    "keeps them listed for 7 days, so it isn't a lifetime total.",
                12.5f, Ui.DIM))
            col.addView(lessonsCard)
            val teachCard = card()
            teachCard.addView(cardTitle("Teach"))
            teachTiles = LinearLayout(this@ProgressActivity).apply {
                orientation = LinearLayout.HORIZONTAL
            }
            teachCard.addView(teachTiles)
            col.addView(teachCard)
            val lookingCard = card()
            lookingCard.addView(cardTitle("What the AI is looking for"))
            lookingText = text("")
            lookingCard.addView(lookingText)
            col.addView(lookingCard)
            val connCard = card()
            connCard.addView(cardTitle("Connection"))
            connText = text("")
            connCard.addView(connText)
            col.addView(connCard)
            setContentView(tabs.root)
        }
        render()
    }

    override fun onResume() {
        super.onResume()
        render()
    }

    private fun render() {
        val db = LearningDb(this)
        val now = System.currentTimeMillis()
        val before = db.all()
        before.filter { QueueLogic.isAgedOutAcked(it, now) }.forEach { db.delete(it.id) }
        val lessonRows = db.all()
        db.close()
        val tdb = TeachDb(this)
        val teachRows = tdb.all()
        val queue = tdb.queueTotals()
        tdb.close()
        val lessons = ProgressLogic.lessonCounts(lessonRows)
        val teach = ProgressLogic.teachCounts(teachRows)
        if (::tabs.isInitialized) {
            tabs.updateBadges(teach.waiting, QueueLogic.waitingCount(lessonRows))
        }
        with(Ui) {
            lessonsTiles.removeAllViews()
            val row1 = tileRow()
            row1.addView(stat(lessons.waiting.toString(), "Waiting to send",
                iconRes("ic_clock"), Ui.AMBER))
            row1.addView(stat(lessons.sent.toString(), "Sent — awaiting confirmation",
                iconRes("ic_send"), Ui.AMBER))
            lessonsTiles.addView(row1)
            val row2 = tileRow()
            row2.addView(stat(lessons.filed.toString(), "Filed ✓",
                iconRes("ic_check"), Ui.SUCCESS))
            row2.addView(stat(lessons.failed.toString(), "Failed",
                iconRes("ic_alert"), Ui.ERROR))
            lessonsTiles.addView(row2)

            teachTiles.removeAllViews()
            teachTiles.addView(stat(teach.waiting.toString(), "Questions waiting for you",
                iconRes("ic_teach"), Ui.PRIMARY))
            teachTiles.addView(stat(teach.onTheirWay.toString(), "Answers on their way",
                iconRes("ic_send"), Ui.AMBER))
            teachTiles.addView(stat(teach.failed.toString(), "Answers failed",
                iconRes("ic_alert"), Ui.ERROR))
        }
        val pairing = settings.pairing()
        lookingText.text = if (pairing == null) {
            "Not connected yet — once this phone is paired, this says " +
                "what the detector's AI can recognise."
        } else {
            ProgressLogic.lookingForText(queue, pairing.petDisplay())
        }
        connText.text = buildString {
            when {
                pairing == null -> append(
                    "Not connected. Open Home Assistant → Bearded Dragon " +
                        "Detector → “Connect the Dragon Learner app”.")
                else -> append("Paired with ${pairing.haLabel}")
            }
            settings.lastSyncAt?.let { append("\nLast lesson confirmed sent: ${HumanTime.format(it)}") }
            append("\nApp version ${BuildInfo.VERSION}")
        }
    }

    private fun tileRow(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
    }
}
