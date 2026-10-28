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

    // -- shouldCheck: the 6 h scheduled-check cadence -------------------

    @Test fun firstEverStartAlwaysChecks() {
        assertTrue(AutoUpdateLogic.shouldCheck(null, 1_000_000L))
    }

    @Test fun checkIsSkippedInsideTheGap() {
        val last = 10_000_000L
        assertFalse(AutoUpdateLogic.shouldCheck(last, last + 1))
        assertFalse(AutoUpdateLogic.shouldCheck(
            last, last + AutoUpdateLogic.CHECK_GAP_MS - 1))
    }

    @Test fun checkRunsAtAndPastTheGapBoundary() {
        val last = 10_000_000L
        assertTrue(AutoUpdateLogic.shouldCheck(
            last, last + AutoUpdateLogic.CHECK_GAP_MS))
        assertTrue(AutoUpdateLogic.shouldCheck(
            last, last + AutoUpdateLogic.CHECK_GAP_MS + 1))
        assertTrue(AutoUpdateLogic.shouldCheck(
            last, last + 24L * 60 * 60 * 1000))
    }

    @Test fun clockSkewBackwardsDoesNotTriggerACheck() {
        val last = 10_000_000L
        assertFalse(AutoUpdateLogic.shouldCheck(last, last - 5000L))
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
