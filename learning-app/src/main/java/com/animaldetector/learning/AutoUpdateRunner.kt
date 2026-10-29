package com.animaldetector.learning

import android.content.Context
import android.content.Intent
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * The ONE automatic-update entry point (v0.4.4). It is evaluated
 * whenever the app comes to the foreground:
 *
 *  - [LearningApp]'s lifecycle callbacks fire it when the app
 *    transitions from background to foreground (started-activity
 *    count 0→1), whatever screen the user returns to — Home,
 *    Lessons, Teach, Settings, a question screen.
 *  - [MainActivity.onResume] fires it too (cold start and every
 *    return to Home) and registers [updateKnownListener] so a
 *    known update surfaces as the Home banner.
 *
 * The gate is the automatic-updates switch ALONE
 * ([AutoUpdateLogic.shouldAutoCheck]): there is no interval gate,
 * so with the switch on every evaluation runs a real check (an
 * in-flight guard keeps overlapping evaluations from doubling the
 * work), and with it off no automatic check runs at all — the
 * manual Settings check is the only path, exactly as before. The
 * last-check stamp is still recorded, for the Settings display;
 * it gates nothing.
 *
 * Each evaluation, before any network check:
 *  1. re-syncs the nightly job's schedule with the switch
 *     ([NightlyUpdateScheduler.apply]), and
 *  2. settles the nightly job's STAGED download
 *     ([AutoUpdateLogic.decideStaged]): a staged version that is
 *     still newer and was never presented is presented immediately
 *     through the same verify gate as a fresh offer, and the fresh
 *     check is skipped for this evaluation; a stale or
 *     already-presented staged copy is cleared.
 *
 * With automatic updates ON, a check that finds a newer version
 * downloads it in the background, SHA-256-verifies it, and brings
 * the installer forward ONCE per version. There is deliberately
 * no background scheduler in this class — the nightly job lives
 * in NightlyUpdateCheck / NightlyUpdateJobService.
 */
object AutoUpdateRunner {

    /** True while an evaluation's background work (staged
     *  presentation ± check ± download ± offer) is running; a
     *  concurrent evaluation never starts a second one. */
    private val inFlight = AtomicBoolean(false)

    /**
     * Set by MainActivity while Home is resumed: called (on an
     * arbitrary thread — the listener must post to its own UI
     * thread) when an update newer than the installed app is known,
     * whether freshly fetched or already cached. Null when Home
     * isn't up; the cached manifest still surfaces the update on
     * Home's next resume and in the Settings update area.
     */
    @Volatile
    var updateKnownListener: ((UpdateInfo) -> Unit)? = null

    fun evaluate(context: Context) {
        val settings = SettingsStore(context)
        // The nightly schedule follows the switch, checked on every
        // evaluation (cheap, and self-heals any missed toggle).
        NightlyUpdateScheduler.apply(context, settings.updateAutoEnabled)
        if (!AutoUpdateLogic.shouldAutoCheck(settings.updateAutoEnabled)) return
        if (!inFlight.compareAndSet(false, true)) {
            // An evaluation is already running; anything it finds
            // surfaces through the same listener / cache.
            surfaceCached(settings)
            return
        }
        val appContext = context.applicationContext
        thread {
            try {
                if (!settleStaged(appContext, settings)) {
                    settings.updateLastCheckAtMs = System.currentTimeMillis()
                    runCheck(appContext, settings)
                }
            } finally {
                inFlight.set(false)
            }
        }
    }

    /**
     * Settle the nightly job's staged download. Returns true when a
     * staged version was handled — presented, or present but not
     * presentable yet (install permission pending) — and this
     * evaluation is done; false when there was nothing to present
     * (nothing staged, or the staged copy was stale and has been
     * cleared) and a fresh check should follow.
     */
    private fun settleStaged(context: Context, settings: SettingsStore): Boolean {
        val stagedCode = settings.updateStagedVersionCode.takeIf { it > 0 }
        return when (val decision = AutoUpdateLogic.decideStaged(
            stagedCode, BuildInfo.VERSION_CODE, settings.updateOfferedVersionCode)) {
            is AutoUpdateLogic.StagedDecision.Present -> {
                presentStaged(context, settings, decision.versionCode)
                true
            }
            AutoUpdateLogic.StagedDecision.Clear -> {
                NightlyUpdateCheck.clearStaged(context, settings)
                false
            }
            AutoUpdateLogic.StagedDecision.None -> false
        }
    }

    /**
     * Present the staged, nightly-verified download through the
     * existing offer path. The staged file is RE-verified against
     * the staged manifest here — AutoUpdateLogic.installDecision
     * stays the only gate to the installer — and only a successful
     * presentation stamps the once-per-version offered record.
     */
    private fun presentStaged(context: Context, settings: SettingsStore, versionCode: Int) {
        val info = settings.updateStagedManifestJson
            ?.let { UpdateChecker.parseManifest(it) }
        val stagedFile = info?.let { NightlyUpdateCheck.stagedFile(context, it) }
        if (info == null || info.versionCode != versionCode ||
            stagedFile == null || !stagedFile.exists()) {
            // The record and the file disagree, or the file is gone:
            // drop the staged state rather than offer a phantom.
            NightlyUpdateCheck.clearStaged(context, settings)
            return
        }
        if (android.os.Build.VERSION.SDK_INT >= 26 &&
            !context.packageManager.canRequestPackageInstalls()) {
            // Same rule as a fresh offer: don't consume anything —
            // the staged copy stays staged, the note explains, and
            // the manual Settings path finishes the setup.
            settings.updateAutoNote =
                "Automatic updates found v${info.versionName} overnight and " +
                    "it is downloaded and verified, ready to install — but " +
                    "Android needs you to allow installs from this app once " +
                    "before it can be brought to you. Open Connection & " +
                    "updates → Updates and tap “Download & install update” — " +
                    "Android will show the permission."
            return
        }
        val actual = UpdateChecker.sha256Hex(stagedFile)
        if (!AutoUpdateLogic.installDecision(
                info, BuildInfo.VERSION_CODE,
                settings.updateOfferedVersionCode, actual)) {
            stagedFile.delete()
            NightlyUpdateCheck.clearStaged(context, settings)
            settings.updateAutoNote =
                "An update to v${info.versionName} was staged overnight, " +
                    "but it didn't match the fingerprint (SHA-256) in the " +
                    "update feed when it was re-checked, so it was deleted " +
                    "and NOT installed. The next automatic check will try again."
            return
        }
        // Verified: move the file into the installer's usual cache
        // home (ApkProvider serves cache/updates), stamp the offer
        // record BEFORE the intent fires, clear the staged state,
        // and bring the installer forward.
        val updatesDir = File(context.cacheDir, "updates").apply { mkdirs() }
        val dest = File(updatesDir, stagedFile.name)
        try {
            stagedFile.copyTo(dest, overwrite = true)
        } catch (e: Exception) {
            // The verified staged copy stays where it is; a later
            // evaluation can present it then.
            return
        }
        stagedFile.delete()
        settings.updateOfferedVersionCode = AutoUpdateLogic.recordOffered(
            settings.updateOfferedVersionCode, info.versionCode)
        NightlyUpdateCheck.clearStaged(context, settings)
        settings.updateAutoNote = null
        fireInstaller(context, dest, info.versionName)
    }

    private fun surfaceCached(settings: SettingsStore) {
        val cached = settings.updateManifestJson
            ?.let { UpdateChecker.parseManifest(it) } ?: return
        if (UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            updateKnownListener?.invoke(cached)
        }
    }

    /** The check itself, on the evaluation's background thread. */
    private fun runCheck(context: Context, settings: SettingsStore) {
        val info = UpdateChecker.fetchManifest()
        if (info == null) {
            // Offline / feed unreachable: surface what is already
            // known rather than going silent.
            surfaceCached(settings)
            return
        }
        settings.updateLastChecked = IsoTime.nowIso()
        if (!UpdateChecker.isNewer(info, BuildInfo.VERSION_CODE)) {
            settings.updateManifestJson = null
            return
        }
        settings.updateManifestJson = UpdateChecker.manifestJsonOf(info)
        when (AutoUpdateLogic.decideOffer(
            settings.updateAutoEnabled, info, BuildInfo.VERSION_CODE,
            settings.updateOfferedVersionCode)) {
            is AutoUpdateLogic.OfferDecision.Offer ->
                autoDownloadAndOffer(context, settings, info)
            AutoUpdateLogic.OfferDecision.None ->
                updateKnownListener?.invoke(info)
        }
    }

    /**
     * The automatic offer, on the check's background thread. Only a
     * SHA-verified download may fire the installer —
     * AutoUpdateLogic.installDecision is the gate, and the offered
     * record is persisted BEFORE the intent fires (a version never
     * pops twice, even across restarts). Any failure writes a plain
     * note into the Settings update area and waits for a later
     * scheduled check; nothing nags in a loop.
     */
    private fun autoDownloadAndOffer(
        context: Context, settings: SettingsStore, info: UpdateInfo
    ) {
        if (android.os.Build.VERSION.SDK_INT >= 26 &&
            !context.packageManager.canRequestPackageInstalls()) {
            // Android's one-time per-app install permission isn't
            // granted yet: don't download, don't record the offer —
            // leave the note and the manual path finishes the setup.
            settings.updateAutoNote =
                "Automatic updates found v${info.versionName}, but Android " +
                    "needs you to allow installs from this app once before " +
                    "it can be brought to you. Open Connection & updates → " +
                    "Updates and tap “Download & install update” — Android " +
                    "will show the permission. Nothing was downloaded."
            return
        }
        try {
            val file = UpdateChecker.downloadApk(info, File(context.cacheDir, "updates")) { pct ->
                UpdateProgressNotify.progress(context, info.versionName, pct)
            }
            val actual = UpdateChecker.sha256Hex(file)
            if (!AutoUpdateLogic.installDecision(
                    info, BuildInfo.VERSION_CODE,
                    settings.updateOfferedVersionCode, actual)) {
                file.delete()
                UpdateProgressNotify.clear(context)
                settings.updateAutoNote =
                    "An automatic update to v${info.versionName} was downloaded, " +
                        "but it didn't match the fingerprint (SHA-256) in the " +
                        "update feed, so it was deleted and NOT installed. " +
                        "The next automatic check will try again."
                return
            }
            settings.updateOfferedVersionCode = AutoUpdateLogic.recordOffered(
                settings.updateOfferedVersionCode, info.versionCode)
            settings.updateAutoNote = null
            // No progress clear here (v0.4.12): when the session
            // route takes the install, its session callback owns
            // clearing the progress when the install finishes —
            // clearing here would erase the install bar the moment
            // it appears.
            fireInstaller(context, file, info.versionName)
        } catch (e: Exception) {
            UpdateProgressNotify.clear(context)
            settings.updateAutoNote =
                "An automatic update to v${info.versionName} couldn't be " +
                    "downloaded (${e.message ?: "connection lost"}). Nothing " +
                    "was installed; the next automatic check will try again."
        }
    }

    private fun fireInstaller(context: Context, file: File, versionName: String) {
        // v0.4.9: the session route reports its outcome back (see
        // UpdateInstaller). The ACTION_VIEW hand-off below is kept
        // only as a fallback for when a session cannot even start.
        // v0.4.12: the session route also drives the install
        // progress and clears it when the session finishes; the
        // fallback has no progress, so clear what the download left.
        if (UpdateInstaller.install(context, file, versionName)) return
        UpdateProgressNotify.clear(context)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(ApkProvider.uriFor(file),
                "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        try {
            context.startActivity(intent)
        } catch (e: Exception) {
            // The banner → Settings path still offers it manually.
        }
    }
}
