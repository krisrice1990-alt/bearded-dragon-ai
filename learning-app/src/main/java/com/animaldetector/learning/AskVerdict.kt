package com.animaldetector.learning

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.widget.Toast
import kotlin.concurrent.thread

/**
 * The live "Is this him?" prompt (v0.1.8). After a capture, the app
 * takes the detector's current verdict from Home Assistant (fetching
 * it first if the record has none) and asks the user to confirm it —
 * right there on the capture screen, not later in a list.
 *
 * Yes  → the example is saved confirmed with the detector's label.
 * No   → the label screen opens so the user can fix it properly.
 * Later → the example stays unconfirmed for the Library.
 *
 * If the detector can't be reached, no fake question is shown: the
 * user is told plainly and the capture stays unconfirmed.
 */
object AskVerdict {

    /**
     * Make sure a record carries the detector's verdict, fetching it
     * from Home Assistant when it's missing. Returns the (possibly
     * updated) record, or null when it doesn't exist. Safe to call from
     * any thread; does its own database work. Used by the capture
     * service so even notification captures get their verdict — and
     * their question — immediately.
     */
    fun fetchInto(context: android.content.Context, exampleId: String): Example? {
        val db = LearningDb(context)
        var rec = db.get(exampleId)
        if (rec != null && rec.aiPrediction == null) {
            val settings = SettingsStore(context)
            val presence = try {
                HaClient(settings).fetchPresence(settings.cameraEntity)
            } catch (e: Exception) { null }
            if (presence != null) {
                rec = rec.copy(
                    aiPrediction = AskLogic.predictionLabel(presence.present),
                    aiConfidence = presence.confidence
                )
                db.update(rec)
            }
        }
        db.close()
        return rec
    }

    fun ask(activity: Activity, exampleId: String) {
        thread {
            val record = fetchInto(activity, exampleId)
            activity.runOnUiThread {
                if (record == null) return@runOnUiThread
                if (!AskLogic.shouldAsk(record.aiPrediction, record.verification)) {
                    if (record.aiPrediction == null) {
                        Toast.makeText(activity,
                            "Saved. Couldn't ask the detector (Home Assistant didn't " +
                                "answer) — label it from the Library.",
                            Toast.LENGTH_LONG).show()
                    }
                    return@runOnUiThread
                }
                val present = record.aiPrediction == Labels.BEARDED_DRAGON
                AlertDialog.Builder(activity)
                    .setTitle(AskLogic.questionTitle(present))
                    .setMessage(
                        AskLogic.verdictText(present, record.aiConfidence) +
                            "\n\nYes saves it as confirmed. No opens the label screen to fix it.")
                    .setPositiveButton("Yes, that's right") { _, _ -> confirm(activity, record) }
                    .setNegativeButton("No — fix it") { _, _ ->
                        activity.startActivity(
                            Intent(activity, LabelActivity::class.java)
                                .putExtra("example_id", record.id))
                    }
                    .setNeutralButton("Later", null)
                    .show()
            }
        }
    }

    private fun confirm(activity: Activity, record: Example) {
        val edited = record.copy(
            confirmedLabel = record.aiPrediction ?: record.confirmedLabel,
            box = if (record.aiPrediction == Labels.NO_DRAGON) null else record.box,
            verification = Labels.CONFIRMED,
            syncState = if (record.syncState == Example.SYNC_ACKED)
                Example.SYNC_PENDING else record.syncState,
            exported = false
        )
        val db = LearningDb(activity)
        db.update(edited)
        db.close()
        Toast.makeText(activity, "Saved — confirmed. Thank you!", Toast.LENGTH_SHORT).show()
    }
}
