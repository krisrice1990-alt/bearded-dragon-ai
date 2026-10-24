package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdaterTest {
    private val manifest = """
        {
          "version_name": "0.2.0",
          "version_code": 5,
          "apk_url": "https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/learning-v0.2.0/DragonLearning-v0.2.0.apk",
          "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
          "size_bytes": 2457600,
          "published_at": "2026-10-25",
          "changelog": "New: screen capture.\nFixed: live view messages."
        }
    """.trimIndent()

    @Test fun parsesFullManifest() {
        val info = UpdateChecker.parseManifest(manifest)
        assertTrue(info != null)
        info!!
        assertEquals("0.2.0", info.versionName)
        assertEquals(5, info.versionCode)
        assertEquals(2457600L, info.sizeBytes)
        assertTrue(info.changelog.contains("screen capture"))
        assertTrue(info.changelog.contains("\n"))
    }

    @Test fun newerComparisonUsesVersionCode() {
        val info = UpdateChecker.parseManifest(manifest)!!
        assertTrue(UpdateChecker.isNewer(info, 4))
        assertFalse(UpdateChecker.isNewer(info, 5))
        assertFalse(UpdateChecker.isNewer(info, 6))
    }

    @Test fun rejectsGarbageAndIncompleteManifests() {
        assertNull(UpdateChecker.parseManifest("not json"))
        assertNull(UpdateChecker.parseManifest("""{"version_name":"1.0"}"""))
        // sha256 must be 64 hex chars
        assertNull(UpdateChecker.parseManifest(
            """{"version_name":"1.0","version_code":9,"apk_url":"https://x/y.apk","sha256":"abc"}"""))
    }

    @Test fun redirectStatusCodesAreRecognised() {
        assertTrue(UpdateChecker.isRedirect(301))
        assertTrue(UpdateChecker.isRedirect(302))
        assertTrue(UpdateChecker.isRedirect(307))
        assertTrue(UpdateChecker.isRedirect(308))
        assertFalse(UpdateChecker.isRedirect(200))
        assertFalse(UpdateChecker.isRedirect(404))
    }

    @Test fun redirectTargetsResolveAndStayHttps() {
        // GitHub release downloads redirect cross-host to release-assets.
        assertEquals(
            "https://release-assets.githubusercontent.com/some/file.apk",
            UpdateChecker.resolveRedirect(
                "https://github.com/o/r/releases/download/v1/app.apk",
                "https://release-assets.githubusercontent.com/some/file.apk"))
        // Relative locations resolve against the current URL.
        assertEquals(
            "https://example.com/new/path",
            UpdateChecker.resolveRedirect("https://example.com/old/path", "/new/path"))
        // Plain http and missing locations are refused.
        assertNull(UpdateChecker.resolveRedirect("https://example.com/a", "http://example.com/b"))
        assertNull(UpdateChecker.resolveRedirect("https://example.com/a", null))
        assertNull(UpdateChecker.resolveRedirect("https://example.com/a", ""))
    }

    @Test fun sha256OfKnownContent() {
        val f = java.io.File.createTempFile("upd", ".bin")
        f.writeBytes("abc".toByteArray(Charsets.UTF_8))
        // SHA-256("abc") is a well-known constant.
        assertEquals(
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            UpdateChecker.sha256Hex(f))
        f.delete()
    }
}
