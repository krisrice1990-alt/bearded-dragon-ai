package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** Same-picture guard (v0.2.1): dedupe by the prepared picture's
 *  SHA-256 — filed blocks forever, waiting blocks while queued, a
 *  permanent failure (or deliberate delete) releases the hash, and the
 *  set persists in its own store so it outlives queue rows. */
class PhotoDedupeTest {

    private val hashA = PhotoDedupe.sha256Hex("photo-a".toByteArray())
    private val hashB = PhotoDedupe.sha256Hex("photo-b".toByteArray())

    @Test fun sha256KnownVectors() {
        // Published SHA-256 test vectors.
        assertEquals(
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            PhotoDedupe.sha256Hex(ByteArray(0)))
        assertEquals(
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            PhotoDedupe.sha256Hex("abc".toByteArray()))
        // Same picture, same hash; different picture, different hash.
        assertEquals(hashA, PhotoDedupe.sha256Hex("photo-a".toByteArray()))
        assertNotEquals(hashA, hashB)
    }

    @Test fun sha256OfFileMatchesBytes() {
        val dir = Files.createTempDirectory("photodedupe").toFile()
        try {
            val f = File(dir, "copy.jpg")
            f.writeBytes("photo-a".toByteArray())
            assertEquals(hashA, PhotoDedupe.sha256Hex(f))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test fun noMatchProceeds() {
        val set = PhotoHashSet()
        assertEquals(PhotoDedupe.Match.NONE, set.check(hashA))
        set.markWaiting(hashA, "evt-1")
        assertEquals(PhotoDedupe.Match.NONE, set.check(hashB))
    }

    @Test fun waitingMatchBlocksAsWaiting() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        assertEquals(PhotoDedupe.Match.WAITING, set.check(hashA))
    }

    @Test fun filedMatchBlocksAsFiled() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        set.markFiledForEvent("evt-1")
        assertEquals(PhotoDedupe.Match.FILED, set.check(hashA))
    }

    @Test fun permanentFailureReleasesWaitingHash() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        set.releaseForEvent("evt-1")
        assertEquals(PhotoDedupe.Match.NONE, set.check(hashA))
    }

    @Test fun releaseNeverRemovesFiled() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        set.markFiledForEvent("evt-1")
        set.releaseForEvent("evt-1")
        assertEquals(PhotoDedupe.Match.FILED, set.check(hashA))
    }

    @Test fun markWaitingNeverDowngradesFiled() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        set.markFiledForEvent("evt-1")
        set.markWaiting(hashA, "evt-2")
        assertEquals(PhotoDedupe.Match.FILED, set.check(hashA))
    }

    @Test fun persistenceRoundTrip() {
        val set = PhotoHashSet()
        set.markWaiting(hashA, "evt-1")
        set.markWaiting(hashB, "evt-2")
        set.markFiledForEvent("evt-2")
        val restored = PhotoHashSet.deserialize(set.serialize())
        assertEquals(PhotoDedupe.Match.WAITING, restored.check(hashA))
        assertEquals(PhotoDedupe.Match.FILED, restored.check(hashB))
        assertEquals(2, restored.size())
        // Malformed lines are skipped, not fatal.
        val messy = PhotoHashSet.deserialize("garbage\n\n$hashA\tNOPE\tevt-9\n")
        assertEquals(0, messy.size())
    }

    @Test fun filePersistenceSurvivesReloadAndOutlivesRows() {
        val dir = Files.createTempDirectory("photodedupe").toFile()
        try {
            val file = File(dir, PhotoDedupe.FILE_NAME)
            // Nothing on disk yet = empty set (first run after install).
            assertEquals(PhotoDedupe.Match.NONE, PhotoDedupe.load(file).check(hashA))
            val set = PhotoDedupe.load(file)
            set.markWaiting(hashA, "evt-1")
            set.markFiledForEvent("evt-1")
            set.save(file)
            // A fresh load — the app-restart shape, with the queue row
            // itself long aged out and deleted — still blocks as filed.
            assertEquals(PhotoDedupe.Match.FILED, PhotoDedupe.load(file).check(hashA))
        } finally {
            dir.deleteRecursively()
        }
    }
}
