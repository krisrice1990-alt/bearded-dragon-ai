package com.animaldetector.learning

/**
 * Automatic-update decisions (v0.4.0), as pure functions so the rules
 * are JVM-unit-testable. The flow they serve (v0.4.4):
 *
 *  1. The gate is the switch alone ([shouldAutoCheck]) — there is
 *     NO interval gate. Every open / foreground-return evaluation
 *     (AutoUpdateRunner) runs a real check when the switch is on,
 *     and a nightly background job (NightlyUpdateCheck) runs the
 *     same pipeline while the app is closed. The persisted
 *     last-check stamp is recorded for the Settings display only;
 *     it gates nothing. The manual Settings check is separate and
 *     ungated, as always.
 *  2. A check that finds a newer version is an auto-OFFER candidate
 *     only per [decideOffer]: switch on, newer than the installed
 *     app, and newer than any version already offered — one pop per
 *     version, ever; a still-newer version offers again.
 *  3. The offered version is downloaded in the background and the
 *     installer intent may fire ONLY through [installDecision],
 *     whose SHA-256 verify gate is absolute: a mismatched (or
 *     unverifiable) download can never reach the install step.
 *
 * Android's own final "Install" tap is the user's — no logic here
 * (or anywhere) can or does skip it.
 */
object AutoUpdateLogic {

    /**
     * THE automatic-check gate (v0.4.4): the switch, and only the
     * switch. No interval, no last-check stamp — with the switch on,
     * every evaluation checks; with it off, no automatic check ever
     * runs (the manual Settings button is the only path).
     */
    fun shouldAutoCheck(autoEnabled: Boolean): Boolean = autoEnabled

    /** What the nightly background job's schedule should do. */
    enum class NightlyAction { ENSURE, CANCEL }

    /** Switch on → the nightly job must exist; off → it must not. */
    fun nightlyAction(autoEnabled: Boolean): NightlyAction =
        if (autoEnabled) NightlyAction.ENSURE else NightlyAction.CANCEL

    sealed interface StagedDecision {
        /** A verified copy of this version was staged by the nightly
         *  job: present it through the offer path now. */
        data class Present(val versionCode: Int) : StagedDecision

        /** Drop the staged state (already installed, or already
         *  presented once — it will not be offered again). */
        object Clear : StagedDecision

        /** Nothing staged. */
        object None : StagedDecision
    }

    /**
     * What an open/resume evaluation does with the nightly job's
     * staged download: present it iff it is still newer than the
     * installed app AND has never been presented (the offered record
     * is stamped only when presentation actually happens). A staged
     * version at or below the installed app is stale — clear it; a
     * staged version at or below the offered record was already
     * presented once — clear it too (the manual Settings path
     * remains, and it downloads its own copy).
     */
    fun decideStaged(
        stagedVersionCode: Int?,
        currentVersionCode: Int,
        offeredVersionCode: Int
    ): StagedDecision {
        val staged = stagedVersionCode ?: return StagedDecision.None
        if (staged <= currentVersionCode) return StagedDecision.Clear
        if (staged <= offeredVersionCode) return StagedDecision.Clear
        return StagedDecision.Present(staged)
    }

    sealed interface OfferDecision {
        /** Download this version in the background and, once verified,
         *  bring the installer forward. */
        data class Offer(val versionCode: Int) : OfferDecision

        /** Stay quiet (the manual offer UI remains the only path). */
        object None : OfferDecision
    }

    /**
     * May [info] become an automatic offer? Requires the switch on, a
     * version newer than the installed [currentVersionCode], and a
     * version newer than [offeredVersionCode] — the version whose
     * installer was already brought forward (0 = none yet). The same
     * version never offers twice, even across restarts, because the
     * offered code is persisted before the intent fires.
     */
    fun decideOffer(
        autoEnabled: Boolean,
        info: UpdateInfo?,
        currentVersionCode: Int,
        offeredVersionCode: Int
    ): OfferDecision {
        if (!autoEnabled) return OfferDecision.None
        if (info == null) return OfferDecision.None
        if (!UpdateChecker.isNewer(info, currentVersionCode)) return OfferDecision.None
        if (info.versionCode <= offeredVersionCode) return OfferDecision.None
        return OfferDecision.Offer(info.versionCode)
    }

    /** The offered-version record only ever moves forward. */
    fun recordOffered(offeredVersionCode: Int, versionCode: Int): Int =
        maxOf(offeredVersionCode, versionCode)

    /** SHA-256 equality, case-insensitive (the feed's value is
     *  normalised lowercase at parse time; the file's is not). */
    fun isVerified(expectedSha256: String, actualSha256: String): Boolean =
        expectedSha256.isNotEmpty() &&
            expectedSha256.equals(actualSha256, ignoreCase = true)

    /**
     * THE VERIFY GATE — the only path from a finished download to the
     * install intent. True requires: the download's SHA-256 matches
     * the feed, the version is still newer than the installed app,
     * and it is not the version already offered. A hash mismatch
     * fails this unconditionally; the caller deletes the bad file and
     * leaves a plain note in the Settings update area instead.
     */
    fun installDecision(
        info: UpdateInfo,
        currentVersionCode: Int,
        offeredVersionCode: Int,
        actualSha256: String
    ): Boolean {
        if (!isVerified(info.sha256, actualSha256)) return false
        if (!UpdateChecker.isNewer(info, currentVersionCode)) return false
        if (info.versionCode <= offeredVersionCode) return false
        return true
    }
}
