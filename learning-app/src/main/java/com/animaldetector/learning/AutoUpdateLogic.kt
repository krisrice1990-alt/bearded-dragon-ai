package com.animaldetector.learning

/**
 * Automatic-update decisions (v0.4.0), as pure functions so the rules
 * are JVM-unit-testable. The flow they serve (MainActivity):
 *
 *  1. On app start, a check runs iff [shouldCheck] (6 h cadence,
 *     persisted last-check time; the manual Settings check ignores
 *     the gap entirely).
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

    /** Scheduled-check cadence: at most one automatic check per 6 h. */
    const val CHECK_GAP_MS = 6L * 60 * 60 * 1000

    /** True when a scheduled check may run: none has run yet, or the
     *  last one is at least [CHECK_GAP_MS] old (boundary inclusive). */
    fun shouldCheck(lastCheckAtMs: Long?, nowMs: Long): Boolean {
        val last = lastCheckAtMs ?: return true
        return nowMs - last >= CHECK_GAP_MS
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
