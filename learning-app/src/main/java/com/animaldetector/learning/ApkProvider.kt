package com.animaldetector.learning

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileNotFoundException

/**
 * Serves files from app-private storage to other apps under a URI
 * grant. AndroidX's FileProvider is off-limits in this framework-only
 * build, so this is the minimal equivalent: a non-exported provider
 * that only ever opens files inside two fixed app directories —
 * cache/updates (downloaded APKs, for the system installer) and
 * files/photos (v2: the camera intent's photo destination) — and
 * refuses anything else. Used with FLAG_GRANT_READ_URI_PERMISSION
 * (installer) / FLAG_GRANT_WRITE_URI_PERMISSION (camera app).
 */
class ApkProvider : ContentProvider() {

    override fun onCreate(): Boolean = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val ctx = context ?: throw FileNotFoundException("no context")
        val segments = uri.pathSegments
        // content://…/<bucket>/<name>; a bare <name> means updates (v0.1.x shape).
        val bucket = if (segments.size >= 2) segments[segments.size - 2] else UPDATES
        val name = uri.lastPathSegment ?: throw FileNotFoundException("no file name")
        val dir = when (bucket) {
            UPDATES -> File(ctx.cacheDir, "updates")
            PHOTOS -> File(ctx.filesDir, "photos")
            else -> throw FileNotFoundException("unknown bucket")
        }.canonicalFile
        val target = File(dir, name).canonicalFile
        if (!target.path.startsWith(dir.path)) {
            throw FileNotFoundException("outside the allowed directory")
        }
        if (mode.contains('w')) {
            dir.mkdirs()
            if (!target.exists()) target.createNewFile()
        } else if (!target.isFile) {
            throw FileNotFoundException("not a file")
        }
        return ParcelFileDescriptor.open(target, ParcelFileDescriptor.parseMode(mode))
    }

    override fun getType(uri: Uri): String {
        val segments = uri.pathSegments
        val bucket = if (segments.size >= 2) segments[segments.size - 2] else UPDATES
        return if (bucket == PHOTOS) "image/jpeg"
        else "application/vnd.android.package-archive"
    }

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?,
                       selectionArgs: Array<out String>?, sortOrder: String?): Cursor? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = 0

    override fun update(uri: Uri, values: ContentValues?, selection: String?,
                        selectionArgs: Array<out String>?): Int = 0

    companion object {
        const val AUTHORITY = "com.animaldetector.learning.apkprovider"
        const val UPDATES = "updates"
        const val PHOTOS = "photos"
        fun uriFor(file: File): Uri = Uri.parse("content://$AUTHORITY/$UPDATES/${file.name}")
        fun photoUriFor(file: File): Uri = Uri.parse("content://$AUTHORITY/$PHOTOS/${file.name}")
    }
}
