package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import java.io.File
import kotlin.concurrent.thread

/**
 * The cog screen (DESIGN.md §4): status only — connection status,
 * re-connect / disconnect, and the Updates section (unchanged rule:
 * check + full notice + SHA-verified download, never silent). There
 * is no settings form anymore; the connection IS the pairing.
 */
class SettingsActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var connText: TextView
    private lateinit var checkResult: TextView
    private lateinit var updateStatus: TextView
    private lateinit var downloadButton: Button
    private var availableUpdate: UpdateInfo? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Connection & updates"))

            col.addView(sectionTitle("Connection"))
            connText = text("")
            col.addView(connText)
            col.addView(bigButton("Check the connection") { checkConnection() })
            checkResult = text("", 15f)
            col.addView(checkResult)
            col.addView(bigButton("Connect again") {
                startActivity(Intent(this@SettingsActivity, ConnectActivity::class.java))
            })
            col.addView(bigButton("Disconnect") { disconnect() })

            col.addView(sectionTitle("Updates"))
            col.addView(text(
                "This app is version ${BuildInfo.VERSION}. Updates are never silent: " +
                    "the app checks, shows you what's new, and only downloads when " +
                    "you tap. The Android installer asks the final tap — that's " +
                    "Android's rule for apps installed from a file.", 13f, Ui.DIM))
            updateStatus = text("", 15f)
            col.addView(updateStatus)
            col.addView(bigButton("Check for updates") { checkForUpdates(manual = true) })
            downloadButton = bigButton("Download & install update") { downloadAndInstall() }
            downloadButton.visibility = View.GONE
            col.addView(downloadButton)
            refreshConnection()
            refreshUpdateSection()
            setContentView(scroll)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshConnection()
    }

    private fun refreshConnection() {
        val pairing = settings.pairing()
        connText.text = when {
            pairing == null -> "Not connected. Open Home Assistant → Bearded Dragon " +
                "Detector → “Connect the Dragon Learner app”."
            else -> "Paired with ${pairing.haLabel}\n" +
                "Sends to: ${pairing.mqttHost}:${pairing.mqttPort}" +
                (if (pairing.mqttTls) " (TLS)" else "") +
                "\nPet: ${pairing.petDisplay()}" +
                (settings.lastSyncAt?.let { "\nLast lesson confirmed sent: $it" } ?: "")
        }
    }

    private fun checkConnection() {
        val pairing = settings.pairing() ?: run {
            checkResult.text = "Not connected yet — use Connect again."
            return
        }
        checkResult.text = "Checking — asking the detector to answer a test…"
        thread {
            val error = LessonSender.testConnection(pairing)
            runOnUiThread {
                checkResult.text = error ?: "Connected ✓ — the detector answered."
            }
        }
    }

    private fun disconnect() {
        settings.clearPairing()
        Toast.makeText(this, "Disconnected. Your waiting photos stay on this phone; " +
            "the detector's teach questions were removed.",
            Toast.LENGTH_LONG).show()
        refreshConnection()
    }

    // -- Updates (unchanged from v0.1.x: notice first, SHA-verified) ----

    private fun refreshUpdateSection() {
        val cached = settings.updateManifestJson?.let { UpdateChecker.parseManifest(it) }
        if (cached != null && UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            availableUpdate = cached
            showAvailableUpdate(cached)
        } else {
            availableUpdate = null
            downloadButton.visibility = View.GONE
            updateStatus.text = "Last checked: ${settings.updateLastChecked ?: "never"} — " +
                "you're on the latest version we know of."
        }
    }

    private fun showAvailableUpdate(info: UpdateInfo) {
        val size = if (info.sizeBytes > 0) " (${info.sizeBytes / 1024} KB download)" else ""
        updateStatus.text = "⬆ Update available: v${info.versionName}$size\n\n" +
            "What's new:\n${info.changelog}\n\nPublished: ${info.publishedAt}"
        downloadButton.visibility = View.VISIBLE
    }

    private fun checkForUpdates(manual: Boolean) {
        if (manual) updateStatus.text = "Checking…"
        thread {
            val result = UpdateChecker.fetchManifestDetailed()
            runOnUiThread {
                settings.updateLastChecked = IsoTime.nowIso()
                when (result) {
                    is UpdateChecker.FetchResult.Err -> {
                        if (manual) updateStatus.text = result.reason +
                            " (Last checked: ${settings.updateLastChecked}.)"
                        refreshUpdateSectionSoft()
                    }
                    is UpdateChecker.FetchResult.Ok -> {
                        val info = result.info
                        if (UpdateChecker.isNewer(info, BuildInfo.VERSION_CODE)) {
                            settings.updateManifestJson = manifestJsonOf(info)
                            availableUpdate = info
                            showAvailableUpdate(info)
                        } else {
                            settings.updateManifestJson = null
                            availableUpdate = null
                            downloadButton.visibility = View.GONE
                            updateStatus.text = "You're up to date — v${BuildInfo.VERSION} " +
                                "is the newest version (checked ${settings.updateLastChecked})."
                        }
                    }
                }
            }
        }
    }

    private fun refreshUpdateSectionSoft() {
        val cached = settings.updateManifestJson?.let { UpdateChecker.parseManifest(it) }
        if (cached != null && UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            availableUpdate = cached
            showAvailableUpdate(cached)
        }
    }

    private fun manifestJsonOf(info: UpdateInfo): String =
        "{\"version_name\":\"${info.versionName}\",\"version_code\":${info.versionCode}," +
            "\"apk_url\":\"${info.apkUrl}\",\"sha256\":\"${info.sha256}\"," +
            "\"size_bytes\":${info.sizeBytes},\"published_at\":\"${info.publishedAt}\"," +
            "\"changelog\":\"${info.changelog.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")}\"}"

    private fun downloadAndInstall() {
        val info = availableUpdate ?: return
        if (android.os.Build.VERSION.SDK_INT >= 26 &&
            !packageManager.canRequestPackageInstalls()) {
            Toast.makeText(this,
                "Android needs you to allow installs from this app once — opening that " +
                    "setting now. Allow it, come back, and tap Download & install again.",
                Toast.LENGTH_LONG).show()
            startActivity(Intent(
                android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                android.net.Uri.parse("package:$packageName")))
            return
        }
        downloadButton.isEnabled = false
        updateStatus.text = "Downloading v${info.versionName}… 0%"
        thread {
            try {
                val file = UpdateChecker.downloadApk(info, File(cacheDir, "updates")) { pct ->
                    runOnUiThread {
                        updateStatus.text = "Downloading v${info.versionName}… " +
                            if (pct >= 0) "$pct%" else "…"
                    }
                }
                val actual = UpdateChecker.sha256Hex(file)
                if (!actual.equals(info.sha256, ignoreCase = true)) {
                    file.delete()
                    throw IllegalStateException(
                        "The download doesn't match its fingerprint (SHA-256 check failed), " +
                            "so it was deleted and NOT installed. Try again; if it keeps " +
                            "happening, tell Kris's Muse.")
                }
                runOnUiThread {
                    updateStatus.text = "Download verified ✓ Opening the installer…"
                    val intent = Intent(Intent.ACTION_VIEW).apply {
                        setDataAndType(ApkProvider.uriFor(file),
                            "application/vnd.android.package-archive")
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                    startActivity(intent)
                    downloadButton.isEnabled = true
                }
            } catch (e: Exception) {
                runOnUiThread {
                    updateStatus.text = "Update download failed: ${e.message}"
                    downloadButton.isEnabled = true
                }
            }
        }
    }
}
