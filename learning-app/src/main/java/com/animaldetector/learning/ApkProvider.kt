package com.animaldetector.learning

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileNotFoundException

/**
 * Serves downloaded update APKs to the system installer. AndroidX's
 * FileProvider is off-limits in this framework-only build, so this is
 * the minimal equivalent: a non-exported provider that only ever
 * opens files inside the app's own cache/updates directory (anything
 * else is refused), used with FLAG_GRANT_READ_URI_PERMISSION on the
 * install intent.
 */
class ApkProvider : ContentProvider() {

    override fun onCreate(): Boolean = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val ctx = context ?: throw FileNotFoundException("no context")
        val updatesDir = File(ctx.cacheDir, "updates").canonicalFile
        val target = File(updatesDir, uri.lastPathSegment ?: "").canonicalFile
        if (!target.path.startsWith(updatesDir.path) || !target.isFile) {
            throw FileNotFoundException("not an update file")
        }
        return ParcelFileDescriptor.open(target, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri): String = "application/vnd.android.package-archive"

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?,
                       selectionArgs: Array<out String>?, sortOrder: String?): Cursor? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = 0

    override fun update(uri: Uri, values: ContentValues?, selection: String?,
                        selectionArgs: Array<out String>?): Int = 0

    companion object {
        const val AUTHORITY = "com.animaldetector.learning.apkprovider"
        fun uriFor(file: File): Uri = Uri.parse("content://$AUTHORITY/${file.name}")
    }
}
