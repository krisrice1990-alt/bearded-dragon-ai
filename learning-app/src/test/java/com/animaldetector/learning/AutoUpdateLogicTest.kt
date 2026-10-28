package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AutoUpdateLogicTest {
    private val sha = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    private val otherSha = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

    private fun info(versionCode: Int, sha256: String = sha) = UpdateInfo(
        versionName = "9.$versionCode",
        versionCode = versionCode,
        apkUrl = "https://example.com/app.apk",
        sha256 = sha256,
        sizeBytes = 1000L,
        changelog = "",
        publishedAt = ""
    )

    // -- shouldAutoCheck: the gate is the switch alone (v0.4.4) ---------
    // There is NO interval gate anymore: no gap constant, no
    // last-check stamp in the decision. On = every open/resume
    // evaluation (and the nightly job) checks; off = no automatic
    // check ever runs.

    @Test fun switchOnAllowsAutomaticChecks() {
        assertTrue(AutoUpdateLogic.shouldAutoCheck(true))
    }

    @Test fun switchOffBlocksAllAutomaticChecks() {
        assertFalse(AutoUpdateLogic.shouldAutoCheck(false))
    }

    // -- nightlyAction: the nightly job follows the switch --------------

    @Test fun switchOnEnsuresTheNightlyJob() {
        assertEquals(AutoUpdateLogic.NightlyAction.ENSURE,
            AutoUpdateLogic.nightlyAction(true))
    }

    @Test fun switchOffCancelsTheNightlyJob() {
        assertEquals(AutoUpdateLogic.NightlyAction.CANCEL,
            AutoUpdateLogic.nightlyAction(false))
    }

    // -- decideStaged: the nightly job's staged download -----------------

    @Test fun nothingStagedIsNoDecision() {
        assertEquals(AutoUpdateLogic.StagedDecision.None,
            AutoUpdateLogic.decideStaged(null, 16, 0))
    }

    @Test fun stagedNewerAndNeverOfferedPresents() {
        assertEquals(AutoUpdateLogic.StagedDecision.Present(17),
            AutoUpdateLogic.decideStaged(17, 16, 0))
        // Still newer than a previous offer record for an older
        // version: presents (the record is stamped at presentation,
        // not at staging, so this was never presented).
        assertEquals(AutoUpdateLogic.StagedDecision.Present(18),
            AutoUpdateLogic.decideStaged(18, 16, 17))
    }

    @Test fun stagedAtOrBelowInstalledIsCleared() {
        assertEquals(AutoUpdateLogic.StagedDecision.Clear,
            AutoUpdateLogic.decideStaged(16, 16, 0))
        assertEquals(AutoUpdateLogic.StagedDecision.Clear,
            AutoUpdateLogic.decideStaged(15, 16, 0))
    }

    @Test fun stagedAlreadyOfferedIsClearedNotPresentedTwice() {
        assertEquals(AutoUpdateLogic.StagedDecision.Clear,
            AutoUpdateLogic.decideStaged(17, 16, 17))
        assertEquals(AutoUpdateLogic.StagedDecision.Clear,
            AutoUpdateLogic.decideStaged(17, 16, 18))
    }

    // -- decideOffer: once per version, switch-gated --------------------

    @Test fun switchOffNeverOffers() {
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(false, info(17), 16, 0))
    }

    @Test fun newerUnofferedVersionOffers() {
        assertEquals(
            AutoUpdateLogic.OfferDecision.Offer(17),
            AutoUpdateLogic.decideOffer(true, info(17), 16, 0))
    }

    @Test fun sameOrOlderThanInstalledNeverOffers() {
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(true, info(16), 16, 0))
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(true, info(15), 16, 0))
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(true, null, 16, 0))
    }

    @Test fun alreadyOfferedVersionNeverOffersTwice() {
        // Same version as the persisted offer record: quiet, even
        // though it is still newer than the installed app (the user
        // may have dismissed the installer; the manual path remains).
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(true, info(17), 16, 17))
        // Feed behind the offer record (shouldn't happen): also quiet.
        assertEquals(
            AutoUpdateLogic.OfferDecision.None,
            AutoUpdateLogic.decideOffer(true, info(17), 16, 18))
    }

    @Test fun stillNewerVersionOffersAgain() {
        assertEquals(
            AutoUpdateLogic.OfferDecision.Offer(18),
            AutoUpdateLogic.decideOffer(true, info(18), 16, 17))
    }

    // -- recordOffered: the record only moves forward -------------------

    @Test fun offeredRecordOnlyMovesForward() {
        assertEquals(17, AutoUpdateLogic.recordOffered(0, 17))
        assertEquals(17, AutoUpdateLogic.recordOffered(17, 17))
        assertEquals(18, AutoUpdateLogic.recordOffered(17, 18))
        assertEquals(18, AutoUpdateLogic.recordOffered(18, 17))
    }

    // -- the verify gate -------------------------------------------------

    @Test fun verifiedHashPassesTheGate() {
        assertTrue(AutoUpdateLogic.installDecision(info(17), 16, 0, sha))
        // The file's digest case may differ from the feed's.
        assertTrue(AutoUpdateLogic.installDecision(info(17), 16, 0, sha.uppercase()))
    }

    @Test fun mismatchedHashCanNeverReachInstall() {
        // Newer + never offered + switch-path all green — the hash
        // alone decides, and a mismatch is an absolute refusal.
        assertFalse(AutoUpdateLogic.installDecision(info(17), 16, 0, otherSha))
        assertFalse(AutoUpdateLogic.installDecision(info(17), 16, 0, ""))
        assertFalse(AutoUpdateLogic.installDecision(info(17), 16, 0, sha.dropLast(2)))
    }

    @Test fun gateAlsoRefusesStaleOrAlreadyOfferedDownloads() {
        assertFalse(AutoUpdateLogic.installDecision(info(16), 16, 0, sha))
        assertFalse(AutoUpdateLogic.installDecision(info(17), 16, 17, sha))
        assertTrue(AutoUpdateLogic.installDecision(info(18), 16, 17, sha))
    }
}
