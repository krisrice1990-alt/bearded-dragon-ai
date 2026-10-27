package com.animaldetector.learning

import java.io.File
import java.util.concurrent.CopyOnWriteArrayList

/**
 * One bounded teach sync session (prep §1.1 shape A — the app's
 * connect-per-run reality; no always-on socket): connect on the
 * paired connection, subscribe to the four teach/v1 downlink
 * topics, collect the retained set, publish any pending answers
 * (subscribe-first, like lessons), pump until the SPEC §11
 * completion rule is met, then close. Questions wait on the broker
 * as retained messages, so nothing needs a standing connection.
 *
 * All calls are blocking; use from a background thread. Nothing
 * here logs payloads, metas, or the pairing token.
 */
object TeachSync {

    private const val CLIENT_TIMEOUT_MS = 3_000
    private const val RUN_CAP_MS = 90_000L
    private const val IDLE_BACKSTOP_MS = 20_000L // stalled-transport backstop only
    private const val ACK_GRACE_MS = 10_000L     // wait for this run's answer acks

    /** Thrown inside a run when the pairing changed under it: the
     *  run's data belongs to a dead pairing — insert nothing more. */
    private class AbortRun : Exception()

    data class RunResult(val error: String? = null)

    private fun clientFor(pairing: Pairing): MqttClient = MqttClient(
        pairing.mqttHost, pairing.mqttPort, pairing.mqttTls,
        pairing.mqttUsername.ifEmpty { null }, pairing.mqttPassword.ifEmpty { null },
        timeoutMs = CLIENT_TIMEOUT_MS
    )

    /** Per-run message state: the completion tracker + ack bookkeeping. */
    private class Session(
        val pairing: Pairing,
        val db: TeachDb,
        val fingerprint: String
    ) {
        val tracker = SyncTracker()
        val awaitingAck = mutableSetOf<String>()
        val resolved = mutableSetOf<String>()
        var lastPublishAt: Long = 0L

        private fun guardFingerprint() {
            if (db.fingerprint() != fingerprint) throw AbortRun()
        }

        fun handle(msg: MqttPackets.IncomingPublish) {
            val (route, id) = TeachContract.route(pairing.node, msg.topic)
            when (route) {
                TeachContract.Route.QUESTION -> {
                    if (id == null || !TeachContract.isValidQuestionId(id)) return
                    val tombstone = msg.payload.isEmpty()
                    tracker.onQuestion(id, tombstone)
                    if (tombstone) applyTombstone(id) else {
                        guardFingerprint()
                        db.saveSealed(id, msg.payload, fingerprint)
                        tryOpen(id)
                    }
                }
                TeachContract.Route.META -> {
                    if (id == null || !TeachContract.isValidQuestionId(id)) return
                    val tombstone = msg.payload.isEmpty()
                    tracker.onMeta(id, tombstone)
                    if (tombstone) applyTombstone(id) else {
                        guardFingerprint()
                        val json = msg.payload.toString(Charsets.UTF_8)
                        val meta = TeachContract.parseMeta(json, id)
                        if (meta != null) db.saveMeta(id, json, meta, fingerprint)
                        else db.saveUnparseableMeta(id, json, fingerprint)
                        tryOpen(id)
                    }
                }
                TeachContract.Route.QUEUE -> {
                    val q = TeachContract.parseQueue(msg.payload.toString(Charsets.UTF_8))
                        ?: return
                    db.setQueueTotals(q)
                    tracker.onQueue(q.pushed)
                }
                TeachContract.Route.ACK -> {
                    if (id == null || !TeachContract.isValidQuestionId(id)) return
                    val ack = TeachContract.parseAck(msg.payload.toString(Charsets.UTF_8))
                    if (ack.questionId != null && ack.questionId != id) return
                    applyAck(id, TeachLogic.outcomeForAck(ack))
                }
                TeachContract.Route.UNKNOWN -> Unit
            }
            TeachEvents.notifyChanged()
        }

        private fun tryOpen(id: String) {
            val row = db.get(id) ?: return
            val metaJson = row.metaJson ?: return
            val sealedPath = row.sealedPath ?: return
            val meta = TeachContract.parseMeta(metaJson, id)
            if (meta == null) {
                db.markOpenResult(id, opened = false)
                return
            }
            val bytes = try {
                File(sealedPath).readBytes()
            } catch (e: Exception) {
                return // file trouble: leave the state; a later run retries
            }
            val opened = SealedImage.open(pairing.pairingToken, meta.nonce, meta.tag, bytes)
            db.markOpenResult(id, opened != null)
        }

        private fun applyTombstone(id: String) {
            val row = db.get(id) ?: return
            val action = TeachLogic.tombstoneAction(TeachLogic.answerStateOf(row.state))
            db.applyTombstone(id, action)
        }

        private fun applyAck(id: String, outcome: TeachLogic.AckOutcome) {
            when (outcome) {
                is TeachLogic.AckOutcome.Complete -> {
                    db.delete(id)
                    resolved.add(id)
                }
                is TeachLogic.AckOutcome.CompleteGone -> {
                    db.delete(id)
                    db.note = "That question was cleared"
                    resolved.add(id)
                }
                is TeachLogic.AckOutcome.Failed -> {
                    val row = db.get(id)
                    if (row?.withdrawn == true) db.delete(id)
                    else db.markAnswerFailed(id, outcome.reason)
                    resolved.add(id)
                }
                is TeachLogic.AckOutcome.Retry -> Unit // stays queued; next run retries
            }
        }
    }

    fun runSession(pairing: Pairing, db: TeachDb): RunResult {
        val fingerprint = TeachLogic.pairingFingerprint(pairing)
        // A pairing change since the last run wipes the old pairing's
        // inbox here (SettingsStore's hook normally beats us to it).
        db.syncFingerprint(fingerprint)
        return try {
            clientFor(pairing).use { client ->
                client.connect()
                val session = Session(pairing, db, fingerprint)
                val collect: (MqttPackets.IncomingPublish) -> Unit = { session.handle(it) }
                for (filter in TeachContract.downlinkFilters(pairing.node)) {
                    client.subscribe(filter, collect)
                }
                // Publish pending answers on this same connection,
                // subscriptions already up (the lessons pattern).
                for (row in db.pendingAnswers()) {
                    if (db.fingerprint() != fingerprint) throw AbortRun()
                    val verdict = row.verdict ?: continue
                    val json = TeachContract.answerJson(
                        pairing.pairingToken, row.questionId, verdict, row.box,
                        row.answeredAt ?: IsoTime.nowIso())
                    client.publishQos1(
                        TeachContract.answerTopic(pairing.node, row.questionId),
                        json.toByteArray(Charsets.UTF_8), onPublish = collect)
                    db.markAnswerPublished(row.questionId)
                    session.awaitingAck.add(row.questionId)
                    session.lastPublishAt = System.currentTimeMillis()
                }
                // Pump: completeness is decided by the SPEC §11 rule
                // (distinct received pairs == latest queue `pushed`),
                // never by the clock; the clock only backstops a
                // stalled transport and bounds the ack wait.
                val start = System.currentTimeMillis()
                var lastMessageAt = start
                while (true) {
                    val now = System.currentTimeMillis()
                    if (now - start > RUN_CAP_MS) break
                    val questionsDone = session.tracker.isComplete()
                    val acksDone = session.awaitingAck.all { it in session.resolved }
                    if (questionsDone && acksDone) break
                    if (!questionsDone && now - lastMessageAt > IDLE_BACKSTOP_MS) break
                    if (questionsDone && !acksDone &&
                        now - session.lastPublishAt > ACK_GRACE_MS) break
                    val msg = client.nextPublish(2_000)
                    if (msg != null) {
                        session.handle(msg)
                        lastMessageAt = System.currentTimeMillis()
                    }
                }
            }
            db.lastSyncAt = IsoTime.nowIso()
            db.lastSyncError = null
            TeachEvents.notifyChanged()
            RunResult()
        } catch (e: AbortRun) {
            // Pairing changed mid-run: stay silent; the new pairing's
            // next run refills the inbox from its own retained set.
            RunResult()
        } catch (e: Exception) {
            val plain = plainError(e)
            try {
                db.lastSyncError = plain
            } catch (ignored: Exception) {
                // Store gone (pairing wiped mid-run): nothing to record on.
            }
            TeachEvents.notifyChanged()
            RunResult(error = plain)
        }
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

/** Unsealing for display: the stored sealed bytes + the row's meta,
 *  opened in memory under the current pairing. Null on any failure —
 *  callers show no picture rather than a broken one (SPEC §10.3). */
object TeachPictures {
    fun unseal(pairing: Pairing, row: TeachQuestion): ByteArray? {
        val metaJson = row.metaJson ?: return null
        val sealedPath = row.sealedPath ?: return null
        val meta = TeachContract.parseMeta(metaJson, row.questionId) ?: return null
        val bytes = try {
            File(sealedPath).readBytes()
        } catch (e: Exception) {
            return null
        }
        return SealedImage.open(pairing.pairingToken, meta.nonce, meta.tag, bytes)
    }
}

/** Change pings for teach screens: any store mutation during a run
 *  (or a run finishing) re-renders whoever is listening. */
object TeachEvents {
    private val listeners = CopyOnWriteArrayList<() -> Unit>()
    fun add(listener: () -> Unit) = listeners.add(listener)
    fun remove(listener: () -> Unit) = listeners.remove(listener)
    fun notifyChanged() {
        for (l in listeners) {
            try {
                l()
            } catch (e: Exception) {
                // A dead screen must not break a sync run.
            }
        }
    }
}

/**
 * Kick a teach sync run from any screen, once at a time — cloned
 * from SendRunner's discipline. Best-effort: if not paired or a run
 * is already going, it does nothing.
 */
object TeachRunner {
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
                val db = TeachDb(activity)
                try {
                    TeachSync.runSession(pairing, db)
                } finally {
                    db.close()
                }
            } catch (e: Exception) {
                // Store states on disk already tell the honest story.
            } finally {
                running.set(false)
                TeachEvents.notifyChanged()
                if (onDone != null) activity.runOnUiThread { onDone.invoke() }
            }
        }
    }
}
