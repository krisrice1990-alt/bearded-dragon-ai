package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

/** HumanTime: stored ISO in, plain local time out — display only. */
class HumanTimeTest {
    private val utc: ZoneId = ZoneId.of("UTC")
    private val stJohns: ZoneId = ZoneId.of("America/St_Johns") // UTC-2:30 in Oct (NDT)
    private val now2026: Instant = Instant.parse("2026-10-28T12:00:00Z")

    @Test fun utcRendersAsIs() {
        assertEquals("Oct 28, 1:08 am",
            HumanTime.format("2026-10-28T01:08:50Z", utc, now2026))
        assertEquals("Oct 27, 6:12 pm",
            HumanTime.format("2026-10-27T18:12:00Z", utc, now2026))
    }

    @Test fun convertsUtcToLocalZone() {
        // 20:12 UTC is 5:42 pm in St. John's (NDT, UTC-2:30).
        assertEquals("Oct 27, 5:42 pm",
            HumanTime.format("2026-10-27T20:12:17Z", stJohns, now2026))
    }

    @Test fun localConversionCanCrossMidnightBackwards() {
        // 01:30 UTC is still the previous evening in St. John's.
        assertEquals("Oct 26, 11:00 pm",
            HumanTime.format("2026-10-27T01:30:00Z", stJohns, now2026))
    }

    @Test fun amPmEdges() {
        assertEquals("Oct 27, 12:00 am",
            HumanTime.format("2026-10-27T00:00:00Z", utc, now2026))
        assertEquals("Oct 27, 12:00 pm",
            HumanTime.format("2026-10-27T12:00:00Z", utc, now2026))
        assertEquals("Oct 27, 11:59 am",
            HumanTime.format("2026-10-27T11:59:00Z", utc, now2026))
        assertEquals("Oct 27, 1:05 pm",
            HumanTime.format("2026-10-27T13:05:00Z", utc, now2026))
    }

    @Test fun otherYearShowsTheYear() {
        val now2027 = Instant.parse("2027-01-15T12:00:00Z")
        assertEquals("Oct 27, 2026, 6:12 pm",
            HumanTime.format("2026-10-27T18:12:00Z", utc, now2027))
        // Same year as "now" (even months later) hides it again.
        assertEquals("Jan 2, 9:00 am",
            HumanTime.format("2027-01-02T09:00:00Z", utc, now2027))
    }

    @Test fun unparseableInputComesBackUnchanged() {
        assertEquals("never", HumanTime.format("never", utc, now2026))
        assertEquals("", HumanTime.format("", utc, now2026))
        assertEquals("not a time", HumanTime.format("not a time", utc, now2026))
        assertEquals("2026-13-99T99:99:99Z",
            HumanTime.format("2026-13-99T99:99:99Z", utc, now2026))
    }
}
