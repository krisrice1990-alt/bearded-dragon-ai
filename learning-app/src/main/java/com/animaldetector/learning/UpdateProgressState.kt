package com.animaldetector.learning

/**
 * The shared, in-memory view of an update in flight (v0.4.12).
 *
 * Until now each progress surface was wired to exactly one phase
 * and one caller: the notification showed background DOWNLOADS,
 * the Settings bar showed a manual download — and the INSTALL
 * phase had no surface at all, in any version. The session copy
 * and the system's install ran invisibly, which read to the owner
 * as "the progress bar doesn't show my progress".
 *
 * Now every producer writes here — UpdateProgressNotify for
 * downloads, UpdateInstaller for the prepare + install phases —
 * and every surface reads here: the notification (rewritten by
 * UpdateProgressNotify on each change), the Home banner bar
 * (MainActivity polls while resumed) and the Settings bar
 * (SettingsActivity polls while resumed). In-memory only: an
 * update that outlives the process still reports its result
 * through the existing stored-note path.
 */
object UpdateProgressState {

    enum class Phase { IDLE, DOWNLOADING, INSTALLING }

    @Volatile
    var phase: Phase = Phase.IDLE
        private set

    /** 0..100, or -1 when the total isn't known (pulsing bar). */
    @Volatile
    var percent: Int = -1
        private set

    @Volatile
    var versionName: String = ""
        private set

    /** What the phase is doing, in words ("Downloading update",
     *  "Preparing the install", "Installing update"). */
    @Volatile
    var label: String = ""
        private set

    fun begin(newPhase: Phase, newVersionName: String, newLabel: String, newPercent: Int) {
        phase = newPhase
        versionName = newVersionName
        label = newLabel
        percent = newPercent
    }

    fun update(newPercent: Int, newLabel: String? = null) {
        percent = newPercent
        if (newLabel != null) label = newLabel
    }

    fun clear() {
        phase = Phase.IDLE
        percent = -1
        versionName = ""
        label = ""
    }
}
