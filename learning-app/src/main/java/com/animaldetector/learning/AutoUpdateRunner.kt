package com.animaldetector.learning

import android.content.Context
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * The ONE automatic-update entry point. It is evaluated whenever
 * the app comes to the foreground:
 *
 *  - [LearningApp]'s lifecycle callbacks fire it when the app
 *    transitions from background to foreground (started-activity
 *    count 0→1), whatever screen the user returns to — Home,
 *    Lessons, Teach, Settings, a question screen.
 *  - [MainActivity.onResume] fires it too (cold start and every
 *    return to Home) and registers [updateKnownListener] so a
 *    known update surfaces as the Home banner.
 *
 * v0.4.14 — CHECK ONLY. The automatic path used to go further
 * (download in the background, stage overnight, bring the
 * installer forward, and in v0.4.13 download-and-wait for a tap),
 * and that machinery is what kept ambushing the owner with the
 * installer — e.g. when he came back to the app after taking a
 * screenshot. The owner replaced the rule: the app CHECKS for
 * updates on its own and says so; installing is the user's own
 * action, through the manual path in Settings ("Download &
 * install update"). So an evaluation here never downloads an APK,
 * never stages one, and never opens the installer. It fetches the
 * feed manifest, caches it (the Home banner and the Settings
 * update area both read the cache), and that is all.
 *
 * The gate is the automatic-updates switch ALONE
 * ([AutoUpdateLogic.shouldAutoCheck]): with it on, every
 * evaluation runs a real check (an in-flight guard keeps
 * overlapping evaluations from doubling the work); with it off,
 * no automatic check runs at all — the manual Settings check is
 * the only path. The last-check stamp is still recorded, for the
 * Settings display; it gates nothing.
 *
 * Staged downloads are retired: an evaluation clears any staged
 * state an older version left behind, so nothing downloaded by
 * the old automatic behaviour can linger as a "ready" install.
 * The nightly job ([NightlyUpdateCheck]) likewise only checks
 * now. [AutoUpdateLogic]'s offer/install decisions remain as the
 * tested record of the old gates; the automatic path no longer
 * calls them.
 */
object AutoUpdateRunner {

    /** True while an evaluation's background check is running; a
     *  concurrent evaluation never starts a second one. */
    private val inFlight = AtomicBoolean(false)

    /**
     * Set by MainActivity while Home is resumed: called (on an
     * arbitrary thread — the listener must post to its own UI
     * thread) when an update newer than the installed app is
     * known, whether freshly fetched or already cached. Null when
     * Home isn't up; the cached manifest still surfaces the update
     * on Home's next resume and in the Settings update area.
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
                // Retire anything the old automatic behaviour staged
                // or left half-presented: from v0.4.14 the automatic
                // path holds no downloaded update, ever.
                if (settings.updateStagedVersionCode > 0 ||
                    settings.updateStagedManifestJson != null) {
                    NightlyUpdateCheck.clearStaged(appContext, settings)
                }
                settings.updateLastCheckAtMs = System.currentTimeMillis()
                runCheck(appContext, settings)
            } finally {
                inFlight.set(false)
            }
        }
    }

    private fun surfaceCached(settings: SettingsStore) {
        val cached = settings.updateManifestJson
            ?.let { UpdateChecker.parseManifest(it) } ?: return
        if (UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            updateKnownListener?.invoke(cached)
        }
    }

    /**
     * The check itself, on the evaluation's background thread.
     * Fetch the feed, cache what it says, surface a newer version
     * — and stop there. Downloading and installing belong to the
     * user's tap on "Download & install update" in Settings.
     */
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
        settings.updateAutoNote =
            "Update v${info.versionName} is available. Automatic " +
                "updates only check — nothing has been downloaded. " +
                "To install it, tap “Download & install update” " +
                "below when you're ready."
        updateKnownListener?.invoke(info)
        AppLog.log("update",
            "v${info.versionName} available; check-only, waiting " +
                "for the user to install from Settings")
    }
}
