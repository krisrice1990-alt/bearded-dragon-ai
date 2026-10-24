package com.animaldetector.learning

import android.app.Activity
import android.os.Bundle
import android.widget.TextView
import kotlin.concurrent.thread

/**
 * Sync Now: publish every pending verified (confirmed/corrected) record to
 * the contract inbox topic at QoS 1, then the retained status message.
 * A record is marked acked ONLY after its PUBACK arrives; failures stay
 * retryable (sync_state=failed, error kept and shown) and are counted as
 * pending uploads in the status message.
 */
class SyncActivity : Activity() {
    private lateinit var logText: TextView
    private lateinit var summaryText: TextView
    private lateinit var settings: SettingsStore

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Sync to Home Assistant"))
            summaryText = text("")
            col.addView(summaryText)
            col.addView(bigButton("Sync now") { syncNow() })
            logText = text("", 14f, Ui.DIM)
            col.addView(logText)
            col.addView(text(
                "Delivery is only claimed after the broker confirms each message (PUBACK). " +
                    "Unconfirmed records are never sent.", 13f, Ui.DIM))
            setContentView(scroll)
        }
        refreshSummary()
    }

    private fun refreshSummary() {
        val db = LearningDb(this)
        val total = db.count()
        val pending = db.pendingCount()
        db.close()
        summaryText.text = "Broker: " +
            (if (settings.mqttConfigured()) "${settings.mqttHost}:${settings.mqttPort}" +
                (if (settings.mqttUseTls) " (TLS)" else "") else "not configured (Settings)") +
            "\nExamples: $total · waiting: $pending" +
            (settings.lastSyncAt?.let { "\nLast sync: $it" } ?: "")
    }

    private fun log(line: String) {
        runOnUiThread { logText.text = logText.text.toString() + line + "\n" }
    }

    private fun syncNow() {
        if (!settings.mqttConfigured()) {
            logText.text = "MQTT broker is not configured — set host/port in Settings first."
            return
        }
        logText.text = ""
        thread {
            val db = LearningDb(this)
            val pending = db.pendingSync()
            if (pending.isEmpty()) log("Nothing pending.")
            var ackedNow = 0
            try {
                MqttClient(
                    settings.mqttHost, settings.mqttPort, settings.mqttUseTls,
                    settings.mqttUsername.ifEmpty { null }, settings.mqttPassword.ifEmpty { null }
                ).use { client ->
                    client.connect()
                    log("Connected to broker.")
                    for (rec in pending) {
                        val attempted = rec.copy(
                            syncState = Example.SYNC_SENT,
                            syncAttempts = rec.syncAttempts + 1
                        )
                        db.update(attempted)
                        try {
                            val json = ContractJson.exampleJson(rec)
                            client.publishQos1(
                                ContractJson.inboxTopic(settings.cameraEntity),
                                json.toByteArray(Charsets.UTF_8), retain = false
                            )
                            db.update(attempted.copy(syncState = Example.SYNC_ACKED, lastError = null))
                            ackedNow++
                            log("✓ ${rec.capturedAt} ${rec.confirmedLabel} — acked")
                        } catch (e: Exception) {
                            val msg = e.message ?: e.javaClass.simpleName
                            db.update(attempted.copy(syncState = Example.SYNC_FAILED, lastError = msg))
                            log("✗ ${rec.capturedAt} — failed, will retry: $msg")
                        }
                    }
                    // Retained status message, republished on every sync.
                    val lastSync = if (ackedNow > 0) IsoTime.nowIso() else settings.lastSyncAt
                    if (ackedNow > 0) settings.lastSyncAt = lastSync
                    val status = ContractJson.statusJson(
                        db.count(), db.pendingCount(), lastSync, BuildInfo.VERSION
                    )
                    try {
                        client.publishQos1(
                            ContractJson.statusTopic(settings.cameraEntity),
                            status.toByteArray(Charsets.UTF_8), retain = true
                        )
                        log("Status message published (retained).")
                    } catch (e: Exception) {
                        log("Status message failed: ${e.message}")
                    }
                }
            } catch (e: Exception) {
                log("Sync failed: ${e.message ?: e.javaClass.simpleName}")
            } finally {
                db.close()
                runOnUiThread { refreshSummary() }
            }
        }
    }
}
