package com.animaldetector.learning

import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Display-only human formatting for stored ISO timestamps
 * ("2026-10-27T20:12:17Z" -> "Oct 27, 5:42 pm" in the reader's zone).
 *
 * Stored values and all logic stay ISO (see [IsoTime]); this object is
 * only ever called at the point a string is put on screen. Unparseable
 * input is returned unchanged — a weird stored value must degrade to
 * the raw string, never to a crash or a made-up time.
 */
object HumanTime {
    private val SAME_YEAR: DateTimeFormatter =
        DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.US)
    private val OTHER_YEAR: DateTimeFormatter =
        DateTimeFormatter.ofPattern("MMM d, yyyy, h:mm a", Locale.US)
    private val AM_PM = Regex(" (AM|PM)$")

    /** [iso] rendered in [zone]; the year is shown only when it
     *  differs from [now]'s year in that zone. */
    fun format(iso: String, zone: ZoneId, now: Instant): String {
        val instant = try {
            Instant.parse(iso.trim())
        } catch (e: Exception) {
            return iso
        }
        val dt = ZonedDateTime.ofInstant(instant, zone)
        val nowYear = ZonedDateTime.ofInstant(now, zone).year
        val pattern = if (dt.year == nowYear) SAME_YEAR else OTHER_YEAR
        // The pattern's marker is "PM"; the house style is "pm".
        return pattern.format(dt).replace(AM_PM) { it.value.lowercase(Locale.US) }
    }

    /** Activity convenience: the device's zone, right now. */
    fun format(iso: String): String =
        format(iso, ZoneId.systemDefault(), Instant.now())
}
