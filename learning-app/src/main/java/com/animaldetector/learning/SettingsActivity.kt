package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.CheckBox
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import java.io.File
import kotlin.concurrent.thread

/**
 * Connection + export settings. Secrets are kept only in app-private
 * SharedPreferences; they are never logged and never included in exports.
 * Restore picks a backup zip and replaces learning.db + images (basic).
 */
class SettingsActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var haUrl: EditText
    private lateinit var haToken: EditText
    private lateinit var cameraEntity: EditText
    private lateinit var mqttHost: EditText
    private lateinit var mqttPort: EditText
    private lateinit var mqttTls: CheckBox
    private lateinit var mqttUser: EditText
    private lateinit var mqttPass: EditText
    private lateinit var tapoIp: EditText
    private lateinit var tapoUser: EditText
    private lateinit var tapoPass: EditText
    private lateinit var modelName: EditText
    private lateinit var modelVersion: EditText
    private lateinit var includeUnverified: CheckBox
    private lateinit var exportText: TextView
    private lateinit var testResult: TextView
    private lateinit var updateStatus: TextView
    private lateinit var downloadButton: android.widget.Button
    private var availableUpdate: UpdateInfo? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Settings"))

            col.addView(label("Home Assistant base URL (e.g. http://192.168.1.10:8123)"))
            haUrl = input("HA URL", settings.haBaseUrl)
            col.addView(haUrl)
            col.addView(label("Home Assistant long-lived access token"))
            haToken = input("Token (from your HA profile page)", settings.haToken, password = true)
            col.addView(haToken)
            col.addView(label("Camera entity"))
            cameraEntity = input("camera.terrarium", settings.cameraEntity)
            col.addView(cameraEntity)

            col.addView(label("MQTT broker host (same broker the add-on uses)"))
            mqttHost = input("Broker IP / hostname", settings.mqttHost)
            col.addView(mqttHost)
            col.addView(label("MQTT port"))
            mqttPort = input("1883", settings.mqttPort.toString())
            col.addView(mqttPort)
            mqttTls = CheckBox(this@SettingsActivity).apply {
                text = "Use TLS"
                isChecked = settings.mqttUseTls
                setTextColor(Ui.TEXT)
                minHeight = dp(48)
            }
            col.addView(mqttTls)
            col.addView(label("MQTT username"))
            mqttUser = input("Username", settings.mqttUsername)
            col.addView(mqttUser)
            col.addView(label("MQTT password"))
            mqttPass = input("Password", settings.mqttPassword, password = true)
            col.addView(mqttPass)

            col.addView(label("Tapo C200 IP (for direct RTSP view, LAN only)"))
            tapoIp = input("Camera IP", settings.tapoIp)
            col.addView(tapoIp)
            col.addView(label("Tapo Camera Account username (NOT your Tapo login)"))
            tapoUser = input("Camera Account user", settings.tapoUser)
            col.addView(tapoUser)
            col.addView(label("Tapo Camera Account password"))
            tapoPass = input("Camera Account password", settings.tapoPass, password = true)
            col.addView(tapoPass)

            col.addView(label("Model name / version (attached to new examples)"))
            modelName = input("bearded_dragon.onnx", settings.modelName)
            col.addView(modelName)
            modelVersion = input("v1", settings.modelVersion)
            col.addView(modelVersion)

            col.addView(bigButton("Test connection") { testConnection() })
            testResult = text("", 15f, Ui.TEXT)
            col.addView(testResult)
            col.addView(bigButton("Save settings") { save() })

            col.addView(title("Updates"))
            col.addView(text("This app is version ${BuildInfo.VERSION}. Updates are never " +
                "silent: the app checks, shows you what's new, and only downloads when " +
                "you tap. The Android installer asks the final tap — that's Android's rule " +
                "for apps installed from a file.", 13f, Ui.DIM))
            updateStatus = text("", 15f, Ui.TEXT)
            col.addView(updateStatus)
            col.addView(bigButton("Check for updates") { checkForUpdates(manual = true) })
            downloadButton = bigButton("Download & install update") { downloadAndInstall() }
            downloadButton.visibility = android.view.View.GONE
            col.addView(downloadButton)
            refreshUpdateSection()

            col.addView(title("Export & backup"))
            includeUnverified = CheckBox(this@SettingsActivity).apply {
                text = "Include unconfirmed / uncertain records in dataset export"
                isChecked = false
                setTextColor(Ui.TEXT)
                minHeight = dp(48)
            }
            col.addView(includeUnverified)
            col.addView(bigButton("Export dataset (.zip)") { exportDataset() })
            col.addView(bigButton("Export full backup (.zip)") { exportBackup() })
            col.addView(bigButton("Restore from backup (.zip)") { pickRestore() })
            exportText = text("", 14f, Ui.DIM)
            col.addView(exportText)
            col.addView(text(
                "Images and the database live in this app's private storage on the phone " +
                    "(images/<uuid>.jpg, learning.db). Exports go to the app's external folder " +
                    "shown after export. Passwords/tokens are never exported.", 13f, Ui.DIM))
            setContentView(scroll)
        }
    }

    private fun applySettings() {
        settings.haBaseUrl = haUrl.text.toString()
        settings.haToken = haToken.text.toString()
        settings.cameraEntity = cameraEntity.text.toString().ifBlank { "camera.terrarium" }
        settings.mqttHost = mqttHost.text.toString()
        settings.mqttPort = mqttPort.text.toString().toIntOrNull() ?: 1883
        settings.mqttUseTls = mqttTls.isChecked
        settings.mqttUsername = mqttUser.text.toString()
        settings.mqttPassword = mqttPass.text.toString()
        settings.tapoIp = tapoIp.text.toString()
        settings.tapoUser = tapoUser.text.toString()
        settings.tapoPass = tapoPass.text.toString()
        settings.modelName = modelName.text.toString()
        settings.modelVersion = modelVersion.text.toString()
    }

    private fun save() {
        applySettings()
        Toast.makeText(this, "Settings saved.", Toast.LENGTH_SHORT).show()
        finish()
    }

    /** Saves the fields first, then checks HA + token + a real camera frame. */
    private fun testConnection() {
        applySettings()
        haUrl.setText(settings.haBaseUrl) // show the normalised address that will be used
        testResult.text = "Testing…"
        thread {
            val result = HaClient(settings).testConnection()
            runOnUiThread { testResult.text = result }
        }
    }

    // -- Updates (Kris's rule: check + full notice, never silent) ---------

    private fun refreshUpdateSection() {
        val cached = settings.updateManifestJson?.let { UpdateChecker.parseManifest(it) }
        if (cached != null && UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            availableUpdate = cached
            showAvailableUpdate(cached)
        } else {
            availableUpdate = null
            downloadButton.visibility = android.view.View.GONE
            updateStatus.text = "Last checked: ${settings.updateLastChecked ?: "never"} — " +
                "you're on the latest version we know of."
        }
    }

    private fun showAvailableUpdate(info: UpdateInfo) {
        val size = if (info.sizeBytes > 0) " (${info.sizeBytes / 1024} KB download)" else ""
        updateStatus.text = "⬆ Update available: v${info.versionName}$size\n\n" +
            "What's new:\n${info.changelog}\n\nPublished: ${info.publishedAt}"
        downloadButton.visibility = android.view.View.VISIBLE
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
                            downloadButton.visibility = android.view.View.GONE
                            updateStatus.text = "You're up to date — v${BuildInfo.VERSION} " +
                                "is the newest version (checked ${settings.updateLastChecked})."
                        }
                    }
                }
            }
        }
    }

    private fun refreshUpdateSectionSoft() {
        // After a failed manual check, keep any previously found update visible.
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
        // Android requires a per-app "install unknown apps" grant first.
        if (android.os.Build.VERSION.SDK_INT >= 26 &&
            !packageManager.canRequestPackageInstalls()) {
            Toast.makeText(this,
                "Android needs you to allow installs from this app once — opening that " +
                    "setting now. Allow it, come back, and tap Download & install again.",
                Toast.LENGTH_LONG).show()
            startActivity(android.content.Intent(
                android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                android.net.Uri.parse("package:$packageName")))
            return
        }
        downloadButton.isEnabled = false
        updateStatus.text = "Downloading v${info.versionName}… 0%"
        thread {
            try {
                val file = UpdateChecker.downloadApk(info, java.io.File(cacheDir, "updates")) { pct ->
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
                    val intent = android.content.Intent(android.content.Intent.ACTION_VIEW).apply {
                        setDataAndType(ApkProvider.uriFor(file),
                            "application/vnd.android.package-archive")
                        addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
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

    private fun exportDir(): File =
        File(getExternalFilesDir(null) ?: filesDir, "exports").apply { mkdirs() }

    private fun shareZip(file: File) {
        // Best-effort share sheet; the saved path is always shown too.
        try {
            val intent = Intent(Intent.ACTION_SEND).apply {
                type = "application/zip"
                putExtra(Intent.EXTRA_STREAM, Uri.fromFile(file))
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(Intent.createChooser(intent, "Share ${file.name}"))
        } catch (e: Exception) {
            // FileUriExposedException etc. — the path message below still applies.
        }
    }

    private fun exportDataset() {
        save()
        thread {
            val db = LearningDb(this)
            val records = db.all()
            val dest = File(exportDir(), "dragon_dataset_${System.currentTimeMillis() / 1000}.zip")
            Exporter.exportDataset(this, records, includeUnverified.isChecked, dest)
            db.close()
            runOnUiThread {
                exportText.text = "Dataset saved to:\n${dest.absolutePath}\n(${dest.length() / 1024} KB)"
                shareZip(dest)
            }
        }
    }

    private fun exportBackup() {
        save()
        thread {
            val db = LearningDb(this)
            val records = db.all()
            val dest = File(exportDir(), "dragon_backup_${System.currentTimeMillis() / 1000}.zip")
            Exporter.exportBackup(this, db, records, dest)
            db.close()
            runOnUiThread {
                exportText.text = "Backup saved to:\n${dest.absolutePath}\n(${dest.length() / 1024} KB)"
                shareZip(dest)
            }
        }
    }

    private fun pickRestore() {
        val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
            type = "application/zip"
            addCategory(Intent.CATEGORY_OPENABLE)
        }
        @Suppress("DEPRECATION")
        startActivityForResult(Intent.createChooser(intent, "Pick a Dragon Learning backup"), 42)
    }

    @Deprecated("framework picker")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != 42 || resultCode != RESULT_OK) return
        val uri = data?.data ?: return
        thread {
            try {
                val tmp = File(cacheDir, "restore.zip")
                contentResolver.openInputStream(uri)?.use { inp ->
                    tmp.outputStream().buffered().use { inp.copyTo(it) }
                } ?: throw IllegalStateException("could not read the picked file")
                val images = Exporter.restoreBackup(this, tmp)
                runOnUiThread {
                    exportText.text = "Restore done: $images image(s) + database replaced. " +
                        "Please close and reopen the app."
                    Toast.makeText(this, "Restored. Please reopen the app.", Toast.LENGTH_LONG).show()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    exportText.text = "Restore failed: ${e.message}"
                }
            }
        }
    }
}
