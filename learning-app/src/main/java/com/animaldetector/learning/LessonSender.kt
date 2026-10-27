package com.animaldetector.learning

import java.io.File
import java.util.UUID

/**
 * Sends queued lessons over MQTT contract v2 (DESIGN.md §1), one
 * broker connection per run: for each lesson, subscribe to its ack
 * topic FIRST, publish the frame (binary JPEG), publish the meta (the
 * commit point), then wait up to ~15 s for the add-on's filing ack.
 * A lesson is marked acked ONLY on a `filed`/`duplicate` ack — never on
 * the broker's PUBACK. The local photo copy is deleted once settled:
 * the lesson lives in Home Assistant from then on.
 *
 * All calls are blocking; use from a background thread.
 */
object LessonSender {

    private const val ACK_WAIT_MS = 15_000L
    private const val CLIENT_TIMEOUT_MS = 20_000

    data class RunResult(
        val settled: Int = 0,
        val unconfirmed: Int = 0,
        val failed: Int = 0,
        val error: String? = null
    )

    private fun clientFor(pairing: Pairing): MqttClient = MqttClient(
        pairing.mqttHost, pairing.mqttPort, pairing.mqttTls,
        pairing.mqttUsername.ifEmpty { null }, pairing.mqttPassword.ifEmpty { null },
        timeoutMs = CLIENT_TIMEOUT_MS
    )

    /**
     * Pairing verification (DESIGN.md §3): publish a tiny test meta
     * (box null, test true — files NOTHING) and wait for the add-on's
     * test ack. Returns null on success, else a plain-language reason.
     */
    fun testConnection(pairing: Pairing): String? {
        val eventId = "test-" + UUID.randomUUID().toString()
        return try {
            clientFor(pairing).use { client ->
                client.connect()
                client.subscribe(ContractV2.ackTopic(pairing.node, eventId))
                client.publishQos1(
                    ContractV2.metaTopic(pairing.node, eventId),
                    ContractV2.testMetaJson(pairing.pairingToken, eventId, IsoTime.nowIso())
                        .toByteArray(Charsets.UTF_8)
                )
                val payload = client.awaitPublish(
                    ContractV2.ackTopic(pairing.node, eventId), ACK_WAIT_MS)
                    ?: return "The detector didn't answer the test. Is the detector " +
                        "app (1.12.59 or newer) running in Home Assistant?"
                val ack = ContractV2.parseAck(payload.toString(Charsets.UTF_8))
                when {
                    ack.testOk -> null
                    ack.status == "error" ->
                        "The detector refused the test: ${ack.reason ?: "unknown reason"}. " +
                            "Connect again from Home Assistant."
                    else -> "The detector answered, but not in a way this app understands."
                }
            }
        } catch (e: Exception) {
            plainError(e)
        }
    }

    /** Send every queued lesson once. Broker/add-on down ⇒ the queue is
     *  left untouched (rows keep their state) and the error is reported.
     *  [hashFile] carries the same-picture guard's state along the run:
     *  a settled lesson's hash becomes FILED (blocked forever); a
     *  permanent failure releases its hash (a deliberate retry of the
     *  same picture stays possible). Unconfirmed changes nothing. */
    fun sendAll(
        pairing: Pairing,
        db: LearningDb,
        settings: SettingsStore,
        hashFile: File? = null
    ): RunResult {
        val pending = db.pendingSync()
        if (pending.isEmpty()) return RunResult()
        val hashes = hashFile?.let { PhotoDedupe.load(it) }
        fun persistHashes() {
            if (hashes != null && hashFile != null) {
                try {
                    hashes.save(hashFile)
                } catch (e: Exception) {
                    // Hash state is a guard, not the lesson itself;
                    // a failed save must never fail a send run.
                }
            }
        }
        var settled = 0
        var unconfirmed = 0
        var failed = 0
        try {
            clientFor(pairing).use { client ->
                client.connect()
                for (rec in pending) {
                    val file = File(rec.imagePath)
                    if (!file.isFile) {
                        db.update(rec.copy(
                            syncState = Example.SYNC_FAILED,
                            lastError = "the photo file is gone from this phone"))
                        hashes?.releaseForEvent(rec.id)
                        persistHashes()
                        failed++
                        continue
                    }
                    if (!SendSizing.fileFits(file)) {
                        db.update(rec.copy(
                            syncState = Example.SYNC_FAILED,
                            lastError = "the photo is too big to send, even squeezed"))
                        hashes?.releaseForEvent(rec.id)
                        persistHashes()
                        failed++
                        continue
                    }
                    val attempted = QueueLogic.beginAttempt(rec)
                    db.update(attempted)
                    try {
                        val ackTopic = ContractV2.ackTopic(pairing.node, rec.id)
                        client.subscribe(ackTopic)
                        client.publishQos1(
                            ContractV2.frameTopic(pairing.node, rec.id), file.readBytes())
                        client.publishQos1(
                            ContractV2.metaTopic(pairing.node, rec.id),
                            ContractV2.metaJson(pairing.pairingToken, rec)
                                .toByteArray(Charsets.UTF_8))
                        val payload = client.awaitPublish(ackTopic, ACK_WAIT_MS)
                        val outcome = QueueLogic.outcomeFor(
                            payload?.let { ContractV2.parseAck(it.toString(Charsets.UTF_8)) })
                        val updated = QueueLogic.applyOutcome(attempted, outcome)
                        db.update(updated)
                        when (outcome) {
                            is QueueLogic.Outcome.Settled -> {
                                settled++
                                hashes?.markFiledForEvent(rec.id)
                                persistHashes()
                                file.delete() // the lesson lives in HA now
                                settings.lastSyncAt = IsoTime.nowIso()
                            }
                            is QueueLogic.Outcome.Failed -> {
                                failed++
                                hashes?.releaseForEvent(rec.id)
                                persistHashes()
                            }
                            is QueueLogic.Outcome.Unconfirmed -> unconfirmed++
                        }
                    } catch (e: Exception) {
                        // Publish/ack-wait trouble for this one row: it
                        // stays sent-unconfirmed and retries next run.
                        db.update(attempted.copy(
                            syncState = Example.SYNC_SENT,
                            lastError = "sent — waiting for the detector to confirm"))
                        unconfirmed++
                    }
                }
            }
        } catch (e: Exception) {
            return RunResult(settled, unconfirmed, failed, error = plainError(e))
        }
        return RunResult(settled, unconfirmed, failed)
    }

    private fun plainError(e: Exception): String {
        val msg = e.message ?: e.javaClass.simpleName
        return when {
            msg.contains("refused", ignoreCase = true) ->
                "The connection was refused — check the detector is running, " +
                    "or connect again from Home Assistant. ($msg)"
            msg.contains("timeout", ignoreCase = true) || msg.contains("timed out", ignoreCase = true) ->
                "Couldn't reach Home Assistant's connection in time. " +
                    "Are you on your home Wi-Fi? ($msg)"
            msg.contains("UnknownHost", ignoreCase = true) || msg.contains("unknown host", ignoreCase = true) ->
                "Couldn't find the Home Assistant connection address. ($msg)"
            else -> "Connection problem: $msg"
        }
    }
}

/**
 * Kick a send run from any screen, once at a time. Best-effort: if not
 * paired or a run is already going, it does nothing.
 */
object SendRunner {
    private val running = java.util.concurrent.atomic.AtomicBoolean(false)

    fun kick(activity: android.app.Activity, onDone: (() -> Unit)? = null) {
        val settings = SettingsStore(activity)
        val pairing = settings.pairing() ?: run { onDone?.invoke(); return }
        if (!running.compareAndSet(false, true)) {
            onDone?.invoke()
            return
        }
        kotlin.concurrent.thread {
            try {
                val db = LearningDb(activity)
                try {
                    LessonSender.sendAll(
                        pairing, db, settings,
                        File(activity.filesDir, PhotoDedupe.FILE_NAME))
                } finally {
                    db.close()
                }
            } catch (e: Exception) {
                // Queue states on disk already tell the honest story.
            } finally {
                running.set(false)
                if (onDone != null) activity.runOnUiThread { onDone.invoke() }
            }
        }
    }
}
