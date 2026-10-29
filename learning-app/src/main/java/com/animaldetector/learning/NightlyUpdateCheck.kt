package com.animaldetector.learning

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import java.io.File
import java.util.Calendar

/**
 * The nightly background update check (v0.4.4) — framework
 * JobScheduler, no libraries. (WorkManager was attempted first and
 * rejected: its AAR manifest forces WAKE_LOCK,
 * RECEIVE_BOOT_COMPLETED and FOREGROUND_SERVICE permissions onto
 * the app, beyond this app's standing three, and the manual build
 * pipeline has no AAR resource/R-class merging to assemble it
 * verifiably. JobScheduler delivers the same behaviour with zero
 * new dependencies and zero new permissions.)
 *
 * Shape: a self-rescheduling one-off job (JobScheduler's periodic
 * jobs cannot be aimed at a time of day; a one-off with a minimum
 * latency can). Each run books the next night (~03:00 local)
 * before it does anything, so the chain survives a failed night;
 * [NightlyUpdateScheduler.apply] additionally re-ensures the job
 * on every app open/resume with the switch on (KEEP: an already
 * pending job is left untouched) and cancels it with the switch
 * off. The job is not persisted across reboots (that would need
 * RECEIVE_BOOT_COMPLETED); the next app open re-ensures it.
 *
 * What a run does ([NightlyUpdateCheck.runOnce]): re-checks the
 * switch, fetches the feed, and if a newer version exists,
 * downloads it, SHA-256-verifies it (a mismatch is deleted and
 * never staged), and STAGES the verified file for the next
 * open/resume evaluation to present (AutoUpdateRunner). It never
 * tries to open the installer from the background — Android
 * blocks background activity starts by design.
 */
object NightlyUpdateScheduler {
    const val JOB_ID = 20240404

    private const val NIGHT_HOUR = 3
    private const val RUN_WINDOW_MS = 60L * 60 * 1000

    /** Keep the schedule in step with the switch (the decision is
     *  AutoUpdateLogic.nightlyAction, pure and tested). */
    fun apply(context: Context, autoEnabled: Boolean) {
        when (AutoUpdateLogic.nightlyAction(autoEnabled)) {
            AutoUpdateLogic.NightlyAction.ENSURE -> ensure(context)
            AutoUpdateLogic.NightlyAction.CANCEL ->
                scheduler(context)?.cancel(JOB_ID)
        }
    }

    /** Book the nightly job if none is pending (KEEP policy). */
    fun ensure(context: Context) {
        val js = scheduler(context) ?: return
        if (js.getPendingJob(JOB_ID) != null) return
        scheduleNext(context, js)
    }

    /** Book the next night's run (~03:00 local, 1 h window,
     *  network required). Called by the job itself to re-arm, and
     *  by [ensure] when nothing is pending. */
    fun scheduleNext(context: Context, js: JobScheduler? = scheduler(context)) {
        val scheduler = js ?: return
        val delay = millisUntilNextNight()
        val info = JobInfo.Builder(
            JOB_ID, ComponentName(context, NightlyUpdateJobService::class.java))
            .setMinimumLatency(delay)
            .setOverrideDeadline(delay + RUN_WINDOW_MS)
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .build()
        scheduler.schedule(info)
    }

    /** Milliseconds from [nowMs] to the next 03:00 local. */
    fun millisUntilNextNight(nowMs: Long = System.currentTimeMillis()): Long {
        val cal = Calendar.getInstance()
        cal.timeInMillis = nowMs
        cal.set(Calendar.HOUR_OF_DAY, NIGHT_HOUR)
        cal.set(Calendar.MINUTE, 0)
        cal.set(Calendar.SECOND, 0)
        cal.set(Calendar.MILLISECOND, 0)
        if (cal.timeInMillis <= nowMs) cal.add(Calendar.DAY_OF_YEAR, 1)
        return cal.timeInMillis - nowMs
    }

    private fun scheduler(context: Context): JobScheduler? =
        try {
            context.getSystemService(JobScheduler::class.java)
        } catch (e: Exception) {
            null
        }
}

object NightlyUpdateCheck {

    /** Where staged downloads wait (app-private, never served by
     *  ApkProvider: presentation first moves the verified file
     *  into the installer's cache/updates home). */
    fun stagedDir(context: Context): File =
        File(context.filesDir, "update-staged").apply { mkdirs() }

    /** The staged file for [info], named exactly as
     *  [UpdateChecker.downloadApk] names its downloads. */
    fun stagedFile(context: Context, info: UpdateInfo): File =
        File(stagedDir(context), "DragonLearning-v${info.versionName}.apk")

    /** Drop the staged state: files and record. */
    fun clearStaged(context: Context, settings: SettingsStore) {
        stagedDir(context).listFiles()?.forEach { it.delete() }
        settings.updateStagedVersionCode = 0
        settings.updateStagedManifestJson = null
    }

    /**
     * One nightly run, on the job's own background thread. Quiet
     * by design: switch off or nothing newer = nothing happens;
     * a failed download or a fingerprint mismatch leaves the
     * plain-words note in the Settings update area and stages
     * nothing.
     */
    fun runOnce(context: Context) {
        val settings = SettingsStore(context)
        // Belt and braces: the schedule follows the switch, and so
        // does the run itself.
        if (!AutoUpdateLogic.shouldAutoCheck(settings.updateAutoEnabled)) return
        val info = UpdateChecker.fetchManifest() ?: return
        settings.updateLastChecked = IsoTime.nowIso()
        settings.updateLastCheckAtMs = System.currentTimeMillis()
        if (!UpdateChecker.isNewer(info, BuildInfo.VERSION_CODE)) return
        if (settings.updateStagedVersionCode == info.versionCode &&
            (settings.updateStagedManifestJson
                ?.let { UpdateChecker.parseManifest(it) }
                ?.let { stagedFile(context, it).exists() } == true)) {
            return // this version is already staged and waiting
        }
        try {
            val file = UpdateChecker.downloadApk(info, stagedDir(context)) { pct ->
                UpdateProgressNotify.progress(context, info.versionName, pct)
            }
            val actual = UpdateChecker.sha256Hex(file)
            if (!AutoUpdateLogic.isVerified(info.sha256, actual)) {
                file.delete()
                UpdateProgressNotify.clear(context)
                settings.updateAutoNote =
                    "An update to v${info.versionName} was downloaded overnight, " +
                        "but it didn't match the fingerprint (SHA-256) in the " +
                        "update feed, so it was deleted and NOT installed. " +
                        "The next automatic check will try again."
                return
            }
            // Commit the staged state: only this file stays, and
            // the record names it + the manifest it verified
            // against (presentation re-verifies before offering).
            stagedDir(context).listFiles()?.forEach {
                if (it.name != file.name) it.delete()
            }
            settings.updateStagedVersionCode = info.versionCode
            settings.updateStagedManifestJson = UpdateChecker.manifestJsonOf(info)
            UpdateProgressNotify.clear(context)
        } catch (e: Exception) {
            UpdateProgressNotify.clear(context)
            settings.updateAutoNote =
                "An update to v${info.versionName} couldn't be downloaded " +
                    "overnight (${e.message ?: "connection lost"}). Nothing " +
                    "was installed; the next automatic check will try again."
        }
    }
}
