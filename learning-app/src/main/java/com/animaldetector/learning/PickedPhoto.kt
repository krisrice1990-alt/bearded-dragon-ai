package com.animaldetector.learning

import java.io.File
import java.io.InputStream

/**
 * "Use a saved picture" (v0.2.1): the pure decisions behind picking an
 * existing photo, kept Android-free so they're unit-tested. The picked
 * picture joins the camera flow exactly: its bytes are copied into the
 * app's own photos dir under a fresh event id, validated as a readable
 * image, then handed to the same Outline screen the camera result
 * opens. No storage permission is involved anywhere — the system
 * picker grants read access to the one picked item.
 */
object PickedPhoto {

    /** Which system picker the device gets. PHOTO_PICKER is the
     *  Android 13+ system photo picker (MediaStore.ACTION_PICK_IMAGES,
     *  the same picker the AndroidX PickVisualMedia contract launches);
     *  older devices fall back to the system GET_CONTENT picker. This
     *  app is framework-only (no AndroidX), so the intents are built in
     *  MainActivity from this choice. */
    enum class PickerKind { PHOTO_PICKER, GET_CONTENT }

    /** MediaStore.ACTION_PICK_IMAGES exists from API 33. */
    const val PHOTO_PICKER_MIN_SDK = 33

    fun pickerKind(sdkInt: Int): PickerKind =
        if (sdkInt >= PHOTO_PICKER_MIN_SDK) PickerKind.PHOTO_PICKER
        else PickerKind.GET_CONTENT

    /** What a picker result means. Cancel / no pick is a quiet STAY:
     *  back on Home, no error, nothing queued. */
    enum class Route { STAY, IMPORT }

    fun route(resultOk: Boolean, hasUri: Boolean): Route =
        if (resultOk && hasUri) Route.IMPORT else Route.STAY

    /** Whether a copied pick may go on to the Outline screen. */
    enum class Accept { OK, EMPTY, NOT_AN_IMAGE }

    fun accept(copiedBytes: Long, decodable: Boolean): Accept = when {
        copiedBytes <= 0L -> Accept.EMPTY
        !decodable -> Accept.NOT_AN_IMAGE
        else -> Accept.OK
    }

    /** Copy the picked item's bytes into [dest] (the same photos dir +
     *  "<event_id>.jpg" name the camera path uses). Returns the number
     *  of bytes written; 0 means nothing readable came back. */
    fun copyTo(input: InputStream, dest: File): Long {
        dest.parentFile?.mkdirs()
        var total = 0L
        input.use { inp ->
            dest.outputStream().use { out ->
                val buf = ByteArray(64 * 1024)
                while (true) {
                    val n = inp.read(buf)
                    if (n < 0) break
                    out.write(buf, 0, n)
                    total += n
                }
            }
        }
        return total
    }
}
