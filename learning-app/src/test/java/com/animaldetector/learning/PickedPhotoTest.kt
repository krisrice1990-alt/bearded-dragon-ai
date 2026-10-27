package com.animaldetector.learning

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.File
import java.nio.file.Files

/** Saved-picture picking (v0.2.1): which system picker a device gets,
 *  how a picker result routes, and what a copied pick must prove
 *  before it may join the camera flow into Outline. */
class PickedPhotoTest {

    @Test fun pickerKindBySdk() {
        // Older devices: the system GET_CONTENT picker.
        assertEquals(PickedPhoto.PickerKind.GET_CONTENT, PickedPhoto.pickerKind(26))
        assertEquals(PickedPhoto.PickerKind.GET_CONTENT, PickedPhoto.pickerKind(32))
        // Android 13+: the system photo picker.
        assertEquals(PickedPhoto.PickerKind.PHOTO_PICKER, PickedPhoto.pickerKind(33))
        assertEquals(PickedPhoto.PickerKind.PHOTO_PICKER, PickedPhoto.pickerKind(35))
    }

    @Test fun pickerResultRouting() {
        assertEquals(PickedPhoto.Route.IMPORT, PickedPhoto.route(resultOk = true, hasUri = true))
        // Cancel / back-out: stay on Home quietly.
        assertEquals(PickedPhoto.Route.STAY, PickedPhoto.route(resultOk = false, hasUri = true))
        assertEquals(PickedPhoto.Route.STAY, PickedPhoto.route(resultOk = false, hasUri = false))
        // An OK result with no item is still just a stay — nothing queued.
        assertEquals(PickedPhoto.Route.STAY, PickedPhoto.route(resultOk = true, hasUri = false))
    }

    @Test fun copiedPickMustBeNonEmptyAndDecodable() {
        assertEquals(PickedPhoto.Accept.EMPTY, PickedPhoto.accept(0, decodable = true))
        assertEquals(PickedPhoto.Accept.EMPTY, PickedPhoto.accept(-1, decodable = false))
        assertEquals(PickedPhoto.Accept.NOT_AN_IMAGE, PickedPhoto.accept(12_345, decodable = false))
        assertEquals(PickedPhoto.Accept.OK, PickedPhoto.accept(12_345, decodable = true))
    }

    @Test fun copyToWritesThePickedBytes() {
        val bytes = ByteArray(200_000) { (it % 251).toByte() }
        val dir = Files.createTempDirectory("pickedphoto").toFile()
        try {
            val dest = File(dir, "evt-1.jpg")
            val n = PickedPhoto.copyTo(ByteArrayInputStream(bytes), dest)
            assertEquals(bytes.size.toLong(), n)
            assertArrayEquals(bytes, dest.readBytes())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test fun copyToEmptyStreamYieldsZeroAndIsRejected() {
        val dir = Files.createTempDirectory("pickedphoto").toFile()
        try {
            val dest = File(dir, "evt-2.jpg")
            val n = PickedPhoto.copyTo(ByteArrayInputStream(ByteArray(0)), dest)
            assertEquals(0L, n)
            // The same reject the picked flow applies before Outline.
            assertEquals(PickedPhoto.Accept.EMPTY, PickedPhoto.accept(n, decodable = false))
        } finally {
            dir.deleteRecursively()
        }
    }
}
