package com.animaldetector.learning

import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * In-app updates. The machinery here is unchanged since v0.1.x: fetch
 * a small JSON manifest, download the APK, verify its SHA-256
 * against the manifest, hand it to the system installer.
 *
 * The UX around it (Kris's standing rule, amended by his v0.4.0
 * order): the system installer dialog always does the install — the
 * one tap stock Android requires for sideloaded apps can never be
 * skipped. What v0.4.0 automates (Settings switch "Automatic
 * updates", default on; decisions in AutoUpdateLogic): a check on
 * every app open or foreground return with NO interval gate
 * (AutoUpdateRunner), a nightly background check that stages a
 * verified download for the next open (NightlyUpdateCheck),
 * background download of a newer version, and bringing the
 * installer forward once per version —
 * only ever for a SHA-verified file. With the switch off, the
 * original flow stands exactly: a clear notice WITH the changelog
 * and size, and a download only when the user taps.
 *
 * Downloader fix (v0.1.5): GitHub release files are never served
 * directly — the download URL answers "302" and sends the client to a
 * different host (release-assets.githubusercontent.com). Android's
 * HttpURLConnection refuses to follow redirects to a different host,
 * so the old downloader died with "HTTP 302" on every real update.
 * Redirects are now followed manually (https only, max 6 hops), and
 * failures report the actual HTTP code / network error instead of a
 * vague message.
 */
data class UpdateInfo(
    val versionName: String,
    val versionCode: Int,
    val apkUrl: String,
    val sha256: String,
    val sizeBytes: Long,
    val changelog: String,
    val publishedAt: String
)

object UpdateChecker {
    /** Where the app looks for its update manifest. */
    const val MANIFEST_URL =
        "https://raw.githubusercontent.com/krisrice1990-alt/bearded-dragon-ai/" +
            "feature/learning-app/learning-app/update.json"

    // Tiny hand-rolled JSON field extraction (same style as Contract.kt;
    // keeps the manifest parser pure-Kotlin and JVM-unit-testable).
    private fun strField(json: String, key: String): String? =
        Regex("\"$key\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"").find(json)
            ?.groupValues?.get(1)
            ?.replace("\\n", "\n")?.replace("\\\"", "\"")?.replace("\\\\", "\\")

    private fun intField(json: String, key: String): Long? =
        Regex("\"$key\"\\s*:\\s*([0-9]+)").find(json)?.groupValues?.get(1)?.toLongOrNull()

    fun parseManifest(json: String): UpdateInfo? {
        val name = strField(json, "version_name") ?: return null
        val code = intField(json, "version_code") ?: return null
        val url = strField(json, "apk_url") ?: return null
        val sha = strField(json, "sha256") ?: return null
        if (name.isBlank() || url.isBlank() || sha.length != 64) return null
        return UpdateInfo(
            versionName = name,
            versionCode = code.toInt(),
            apkUrl = url,
            sha256 = sha.lowercase(),
            sizeBytes = intField(json, "size_bytes") ?: 0L,
            changelog = strField(json, "changelog") ?: "",
            publishedAt = strField(json, "published_at") ?: ""
        )
    }

    fun isNewer(info: UpdateInfo, currentVersionCode: Int): Boolean =
        info.versionCode > currentVersionCode

    /** Serialise back to the manifest shape [parseManifest] reads —
     *  used to persist a known/staged update (SettingsStore). */
    fun manifestJsonOf(info: UpdateInfo): String =
        "{\"version_name\":\"${info.versionName}\",\"version_code\":${info.versionCode}," +
            "\"apk_url\":\"${info.apkUrl}\",\"sha256\":\"${info.sha256}\"," +
            "\"size_bytes\":${info.sizeBytes},\"published_at\":\"${info.publishedAt}\"," +
            "\"changelog\":\"${info.changelog.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")}\"}"

    // -- HTTP with manual redirect following ----------------------------

    fun isRedirect(code: Int): Boolean =
        code == 301 || code == 302 || code == 303 || code == 307 || code == 308

    /** Resolve a redirect Location against the current URL. Only https
     *  targets are accepted; anything else returns null (refused). */
    fun resolveRedirect(currentUrl: String, location: String?): String? {
        if (location.isNullOrBlank()) return null
        return try {
            val resolved = URL(URL(currentUrl), location)
            if (resolved.protocol == "https") resolved.toString() else null
        } catch (e: Exception) {
            null
        }
    }

    /**
     * Open a GET connection and follow redirects by hand (Android's
     * HttpURLConnection will not follow a redirect to a different
     * host, and GitHub release downloads always redirect). Returns the
     * final connection with a 200 response; throws IllegalStateException
     * naming the HTTP code and host on any other outcome.
     */
    private fun openFollowingRedirects(startUrl: String): HttpURLConnection {
        var url = startUrl
        var hops = 0
        while (true) {
            val conn = URL(url).openConnection() as HttpURLConnection
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 10000
            conn.readTimeout = 30000
            conn.setRequestProperty("Accept", "*/*")
            val code = conn.responseCode
            when {
                code == 200 -> return conn
                isRedirect(code) -> {
                    val next = resolveRedirect(url, conn.getHeaderField("Location"))
                    conn.disconnect()
                    if (next == null || hops >= 6) {
                        throw IllegalStateException(
                            "The download server kept redirecting (HTTP $code at ${URL(url).host}).")
                    }
                    url = next
                    hops++
                }
                else -> {
                    val host = URL(url).host
                    conn.disconnect()
                    throw IllegalStateException("HTTP $code from $host")
                }
            }
        }
    }

    /** Result of a manifest check: either the info, or WHY it failed. */
    sealed interface FetchResult {
        data class Ok(val info: UpdateInfo) : FetchResult
        data class Err(val reason: String) : FetchResult
    }

    fun fetchManifestDetailed(url: String = MANIFEST_URL): FetchResult {
        return try {
            val conn = openFollowingRedirects(url)
            try {
                val body = conn.inputStream.readBytes().toString(Charsets.UTF_8)
                val info = parseManifest(body)
                if (info != null) FetchResult.Ok(info)
                else FetchResult.Err("The update feed answered, but its contents couldn't be read.")
            } finally {
                conn.disconnect()
            }
        } catch (e: IllegalStateException) {
            FetchResult.Err("Couldn't reach the update feed: ${e.message}")
        } catch (e: Exception) {
            FetchResult.Err("Couldn't reach the update feed: ${e.message ?: "no connection"}")
        }
    }

    /** Blocking fetch; null on any failure (used by the silent launch check). */
    fun fetchManifest(url: String = MANIFEST_URL): UpdateInfo? =
        (fetchManifestDetailed(url) as? FetchResult.Ok)?.info

    fun sha256Hex(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                digest.update(buf, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    /**
     * Blocking download with progress callbacks (0..100, or -1 when the
     * total size is unknown). Follows redirects, downloads to a .part
     * file first and only renames it when complete, and checks the
     * byte count when the server states one. The caller MUST verify
     * sha256Hex(file) against the manifest before install.
     */
    fun downloadApk(info: UpdateInfo, destDir: File, onProgress: (Int) -> Unit): File {
        destDir.mkdirs()
        val dest = File(destDir, "DragonLearning-v${info.versionName}.apk")
        val part = File(destDir, dest.name + ".part")
        val conn = openFollowingRedirects(info.apkUrl)
        try {
            val total = if (info.sizeBytes > 0) info.sizeBytes else conn.contentLengthLong
            var done = 0L
            conn.inputStream.use { input ->
                part.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    var lastPct = -1
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        done += n
                        val pct = if (total > 0) ((done * 100) / total).toInt() else -1
                        if (pct != lastPct) {
                            lastPct = pct
                            onProgress(pct)
                        }
                    }
                }
            }
            if (total > 0 && done != total) {
                throw IllegalStateException(
                    "The download stopped early ($done of $total bytes). Check the connection and try again.")
            }
            if (dest.exists()) dest.delete()
            if (!part.renameTo(dest)) {
                part.copyTo(dest, overwrite = true)
                part.delete()
            }
            return dest
        } catch (e: Exception) {
            part.delete()
            if (e is IllegalStateException) throw e
            throw IllegalStateException("Download failed: ${e.message ?: "connection lost"}")
        } finally {
            conn.disconnect()
        }
    }
}
