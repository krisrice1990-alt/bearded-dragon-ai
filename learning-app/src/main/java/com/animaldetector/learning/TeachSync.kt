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
    private const val REQUEST_DRAIN_MS = 5_000L  // request settled: let the set finish landing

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

        // Teach on demand (SPEC §14): this run's view of the
        // outstanding picture request, mirrored to TeachDb on every
        // change (the DB is the cross-run truth; this is the pump's).
        var outstanding: TeachLogic.TeachRequest? = db.outstandingRequest()
        var requestSettled: Boolean = false
        var requestReplayed: Boolean = false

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
                TeachContract.Route.REQUEST_STATUS -> {
                    if (id == null || !TeachContract.isValidRequestId(id)) return
                    val status = TeachContract.parseRequestStatus(
                        msg.payload.toString(Charsets.UTF_8))
                    // Only OUR outstanding request's status counts —
                    // the topic id and the payload id must both be it.
                    // Statuses for retired ids change nothing.
                    val current = outstanding ?: return
                    if (id != current.requestId || status.requestId != current.requestId) return
                    guardFingerprint()
                    applyRequestStatus(TeachLogic.outcomeForRequestStatus(status))
                }
                TeachContract.Route.UNKNOWN -> Unit
            }
            TeachEvents.notifyChanged()
        }

        /** A request outcome lands (SPEC §14.6): `sent` links the
         *  item and the wait continues for the item itself; every
         *  other known outcome ends the wait with its plain note. */
        private fun applyRequestStatus(outcome: TeachLogic.RequestOutcome) {
            when (outcome) {
                is TeachLogic.RequestOutcome.StillWaiting -> Unit
                is TeachLogic.RequestOutcome.Sent -> {
                    val linked = (outstanding ?: return).copy(questionId = outcome.questionId)
                    outstanding = linked
                    db.setOutstandingRequest(linked)
                }
                is TeachLogic.RequestOutcome.NoPicture -> endRequest(outcome.note)
                is TeachLogic.RequestOutcome.RateLimited -> endRequest(outcome.note)
                is TeachLogic.RequestOutcome.FailedPermanent -> endRequest(outcome.note)
                is TeachLogic.RequestOutcome.TransientError -> endRequest(outcome.note)
            }
        }

        private fun endRequest(note: String) {
            db.requestNote = note
            db.clearOutstandingRequest()
            outstanding = null
            requestSettled = true
        }

        /** The 90 s deadline passed unresolved: retire the id and
         *  leave the plain timeout note (prep §1, lazy expiry). A
         *  picture that still arrives later rows in as a requested
         *  entry on its meta flag alone — never dropped. */
        fun expireRequestIfDue(nowMs: Long) {
            val current = outstanding ?: return
            if (TeachLogic.requestPhase(current, nowMs) != TeachLogic.RequestPhase.EXPIRED) return
            endRequest(TeachLogic.REQUEST_TIMEOUT_NOTE)
        }

        /** A READY requested row resolves the wait when it is the
         *  outstanding request's item — or, when `sent` was lost and
         *  no id is linked yet, the (only possible) requested item:
         *  §14.7 keeps at most one requested item waiting. */
        private fun noteItemReady(id: String) {
            val current = outstanding ?: return
            if (current.questionId != null && current.questionId != id) return
            db.clearOutstandingRequest()
            outstanding = null
            requestSettled = true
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
            if (opened != null && meta.requested) noteItemReady(id)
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

    fun runSession(pairing: Pairing, db: TeachDb): RunResult =
        run(pairing, db, waitForRequest = false)

    /** A teach session kicked by the picture-request button: same
     *  bounded session, but the pump waits on the REQUEST (its 90 s
     *  deadline is the only clock) instead of ending on the usual
     *  idle backstop. */
    fun runRequestSession(pairing: Pairing, db: TeachDb): RunResult =
        run(pairing, db, waitForRequest = true)

    private fun run(pairing: Pairing, db: TeachDb, waitForRequest: Boolean): RunResult {
        val fingerprint = TeachLogic.pairingFingerprint(pairing)
        // A pairing change since the last run wipes the old pairing's
        // inbox here (SettingsStore's hook normally beats us to it).
        db.syncFingerprint(fingerprint)
        return try {
            clientFor(pairing).use { client ->
                client.connect()
                val session = Session(pairing, db, fingerprint)
                val collect: (MqttPackets.IncomingPublish) -> Unit = { session.handle(it) }
                val filters = TeachContract.sessionFilters(pairing.node)
                val ackFilter = TeachContract.ackFilter(pairing.node)
                // Answers first (v0.4.11): the ack subscription goes
                // up, pending answers go out, and only then do the
                // bulk question/meta subscriptions happen. The old
                // order subscribed to everything first — and on a
                // weak connection the meta subscription's SUBACK
                // timeout aborted the run BEFORE any answer was
                // published, so answers sat "waiting to send" check
                // after check (owner's log, 2026-10-29). Acks can't
                // be missed in this order — their subscription
                // predates the publishes — and a published-but-
                // unacked answer is republished by a later run
                // (pendingAnswers covers ANSWER_SENT too).
                client.subscribe(ackFilter, collect)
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
                for (filter in filters) {
                    if (filter != ackFilter) client.subscribe(filter, collect)
                }
                // Teach on demand: reconcile an outstanding picture
                // request before pumping — retire it if its deadline
                // passed, else REPLAY it once. The replay carries
                // the SAME request_id and the original requested_at:
                // add-on-side it re-publishes the recorded status
                // and grabs no second frame (SPEC §14.2). This is
                // how a status lost to a dead session is harvested.
                session.expireRequestIfDue(System.currentTimeMillis())
                val outstandingNow = session.outstanding
                if (outstandingNow != null &&
                    TeachLogic.shouldReplayRequest(
                        outstandingNow, System.currentTimeMillis(), session.requestReplayed)) {
                    if (db.fingerprint() != fingerprint) throw AbortRun()
                    val json = TeachContract.requestJson(
                        pairing.pairingToken, outstandingNow.requestId,
                        IsoTime.format(outstandingNow.requestedAtMs))
                    client.publishQos1(
                        TeachContract.requestTopic(pairing.node, outstandingNow.requestId),
                        json.toByteArray(Charsets.UTF_8), onPublish = collect)
                    session.requestReplayed = true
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
                    // Lazy request-deadline expiry, observed here.
                    session.expireRequestIfDue(now)
                    val questionsDone = session.tracker.isComplete()
                    val acksDone = session.awaitingAck.all { it in session.resolved }
                    val requestDone = session.outstanding == null
                    if (waitForRequest) {
                        if (questionsDone && acksDone && requestDone) break
                        // While the request is outstanding, the idle
                        // backstop must NOT end the run — a healthy
                        // camera grab can be silent longer than
                        // 20 s; the request deadline (checked above)
                        // is the only clock. Once it settles, a short
                        // drain lets the rest of the set land.
                        if (requestDone && now - lastMessageAt > REQUEST_DRAIN_MS) break
                    } else {
                        if (questionsDone && acksDone) break
                        if (!questionsDone && now - lastMessageAt > IDLE_BACKSTOP_MS) break
                        if (questionsDone && !acksDone &&
                            now - session.lastPublishAt > ACK_GRACE_MS) break
                    }
                    val msg = client.nextPublish(2_000)
                    if (msg != null) {
                        session.handle(msg)
                        lastMessageAt = System.currentTimeMillis()
                    }
                }
                // Post-check reconciliation (v0.4.8): if this run
                // heard the queue message, its live set is what the
                // add-on still publishes. Any waiting question of
                // ours that never arrived is gone on the HA side —
                // drop it, so a retraction lost across an add-on
                // restart cannot leave a zombie question behind.
                // (TeachLogic.sweepCandidates holds the safety
                // rules: answers, requested pictures and withdrawn
                // shells are never swept.)
                if (session.tracker.hasQueue()) {
                    val stale = TeachLogic.sweepCandidates(
                        db.all().map {
                            TeachLogic.SweepRow(
                                it.questionId, it.state, it.requested,
                                it.withdrawn)
                        },
                        session.tracker.liveIds())
                    if (stale.isNotEmpty()) {
                        stale.forEach { db.delete(it) }
                        AppLog.log("teach",
                            "check swept ${stale.size} question(s) " +
                                "the detector no longer has")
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
 * is already going, a plain kick does nothing.
 *
 * A REQUEST kick is different: it must never be silently swallowed
 * (prep §2). It sets [wantRequest]; if a run is already in flight,
 * that run's worker takes the request session as its next slot.
 * Either way a request session runs, and any session reconciles
 * the persisted outstanding request (replay/expiry) regardless.
 */
object TeachRunner {
    private val running = java.util.concurrent.atomic.AtomicBoolean(false)
    private val wantRequest = java.util.concurrent.atomic.AtomicBoolean(false)

    fun kick(activity: android.app.Activity, onDone: (() -> Unit)? = null) =
        start(activity, request = false, onDone = onDone)

    fun kickRequest(activity: android.app.Activity, onDone: (() -> Unit)? = null) =
        start(activity, request = true, onDone = onDone)

    private fun start(
        activity: android.app.Activity,
        request: Boolean,
        onDone: (() -> Unit)?
    ) {
        val settings = SettingsStore(activity)
        val pairing = settings.pairing() ?: run { onDone?.invoke(); return }
        if (request) wantRequest.set(true)
        if (!running.compareAndSet(false, true)) {
            // A worker is already going: a queued request is picked
            // up as its next slot (see the worker loop); a plain
            // kick simply does nothing, as before.
            onDone?.invoke()
            return
        }
        kotlin.concurrent.thread {
            try {
                val db = TeachDb(activity)
                try {
                    while (true) {
                        if (wantRequest.getAndSet(false)) {
                            TeachSync.runRequestSession(pairing, db)
                        } else {
                            TeachSync.runSession(pairing, db)
                        }
                        if (!wantRequest.get()) break
                    }
                    val waitingCount = db.all().count { it.state == TeachState.READY }
                    val failedCount = db.all().count {
                        it.state == TeachState.ANSWER_FAILED }
                    val syncError = db.lastSyncError
                    if (syncError != null) {
                        AppLog.log("teach", "check failed: $syncError")
                    } else {
                        AppLog.log("teach",
                            "check finished: $waitingCount question(s) waiting" +
                                if (failedCount > 0) {
                                    ", $failedCount answer(s) failed to send"
                                } else {
                                    ""
                                })
                    }
                    // v0.4.7: the pile-up notification. The decision
                    // is TeachNotify's pure rule over the persisted
                    // last-posted count; the DB's READY rows are the
                    // truth either way (a failed check changes
                    // nothing about what's already waiting here).
                    val lastPosted = db.notifyLastCount
                    when {
                        TeachNotify.shouldPost(waitingCount, lastPosted) -> {
                            TeachNotifier.post(activity.applicationContext, waitingCount)
                            db.notifyLastCount = waitingCount
                        }
                        TeachNotify.shouldClear(waitingCount, lastPosted) -> {
                            TeachNotifier.clear(activity.applicationContext)
                            db.notifyLastCount = -1
                        }
                    }
                } finally {
                    db.close()
                }
            } catch (e: Exception) {
                // Store states on disk already tell the honest story;
                // the app log now keeps the exception itself too.
                AppLog.log("teach",
                    "check crashed: ${e.javaClass.simpleName}: ${e.message ?: ""}")
            } finally {
                running.set(false)
                TeachEvents.notifyChanged()
                if (onDone != null) activity.runOnUiThread { onDone.invoke() }
            }
        }
    }
}
