package com.animaldetector.learning

import java.io.File
import java.security.MessageDigest

/**
 * Same-picture duplicate guard (v0.2.1): a photo that is already
 * queued or already filed in the learning must not be put through
 * twice, even as a brand-new send. Dedupe is by the PICTURE — the
 * SHA-256 of the prepared (downscaled) JPEG bytes about to be queued,
 * computed in OutlineActivity where both input paths (camera, saved
 * picture) converge — never by event id: the add-on's own dedupe is
 * per-event and cannot see a re-submitted photo under a new id.
 *
 * The hash set is its own store (a small file alongside the queue
 * data, FILE_NAME in the app's files dir) because it must outlive
 * queue rows: acked rows are deleted when they age out, and the
 * filed hashes must NOT go with them. States per hash:
 *  - WAITING: queued (waiting / sending / sent-unconfirmed);
 *  - FILED: the add-on confirmed it — blocked forever.
 * A permanent send failure RELEASES a WAITING hash, so deliberately
 * sending the same picture again after a real failure still works.
 * All of this stays on the phone: no hash ever enters the MQTT
 * contract. Pure JVM (java.io / java.security) so it's unit-tested.
 */
object PhotoDedupe {

    const val FILE_NAME = "photo_hashes.tsv"

    enum class State { WAITING, FILED }

    /** What a hash lookup at queue time decides. */
    enum class Match { NONE, WAITING, FILED }

    fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).toHex()

    fun sha256Hex(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { inp ->
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = inp.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().toHex()
    }

    private fun ByteArray.toHex(): String =
        joinToString("") { "%02x".format(it) }

    /** Load the persisted set; a missing/unreadable file = empty set. */
    fun load(file: File): PhotoHashSet {
        if (!file.isFile) return PhotoHashSet()
        return try {
            PhotoHashSet.deserialize(file.readText())
        } catch (e: Exception) {
            PhotoHashSet()
        }
    }
}

/** The persisted hash set: hash -> (state, the event id that owns it). */
class PhotoHashSet {
    private data class Entry(val state: PhotoDedupe.State, val eventId: String)

    private val entries = LinkedHashMap<String, Entry>()

    fun check(hash: String): PhotoDedupe.Match = when (entries[hash]?.state) {
        null -> PhotoDedupe.Match.NONE
        PhotoDedupe.State.WAITING -> PhotoDedupe.Match.WAITING
        PhotoDedupe.State.FILED -> PhotoDedupe.Match.FILED
    }

    /** Record a freshly queued photo. Never downgrades a FILED hash. */
    fun markWaiting(hash: String, eventId: String) {
        if (entries[hash]?.state == PhotoDedupe.State.FILED) return
        entries[hash] = Entry(PhotoDedupe.State.WAITING, eventId)
    }

    /** The add-on confirmed the lesson for [eventId] is filed. */
    fun markFiledForEvent(eventId: String) {
        val hash = entries.entries.firstOrNull { it.value.eventId == eventId }?.key
            ?: return
        entries[hash] = Entry(PhotoDedupe.State.FILED, eventId)
    }

    /**
     * A permanent failure (or a deliberate queue delete) frees the
     * photo for a second chance: drop its WAITING entry. FILED
     * entries are never released — filed stays filed.
     */
    fun releaseForEvent(eventId: String) {
        val it = entries.entries.iterator()
        while (it.hasNext()) {
            val e = it.next()
            if (e.value.eventId == eventId && e.value.state == PhotoDedupe.State.WAITING) {
                it.remove()
            }
        }
    }

    fun size(): Int = entries.size

    /** One line per hash: hash <TAB> state <TAB> event id, sorted by
     *  hash so the file is stable and diff-able. */
    fun serialize(): String =
        entries.entries.sortedBy { it.key }.joinToString("\n") { (hash, e) ->
            "$hash\t${e.state.name}\t${e.eventId}"
        }

    fun save(file: File) {
        file.parentFile?.mkdirs()
        file.writeText(serialize())
    }

    companion object {
        /** Tolerant reader: malformed lines are skipped, a missing
         *  event-id column reads as "" (older/hand-edited files). */
        fun deserialize(text: String): PhotoHashSet {
            val set = PhotoHashSet()
            for (line in text.lines()) {
                val parts = line.split("\t")
                if (parts.size < 2) continue
                val state = try {
                    PhotoDedupe.State.valueOf(parts[1].trim())
                } catch (e: Exception) {
                    continue
                }
                val hash = parts[0].trim()
                if (hash.isEmpty()) continue
                set.entries[hash] = Entry(state, parts.getOrNull(2)?.trim() ?: "")
            }
            return set
        }
    }
}
