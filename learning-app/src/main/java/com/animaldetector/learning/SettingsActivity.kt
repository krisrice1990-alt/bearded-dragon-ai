package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.widget.Button
import android.widget.ProgressBar
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import java.io.File
import kotlin.concurrent.thread

/**
 * The cog screen (DESIGN.md §4): status only — connection status,
 * re-connect / disconnect, and the Updates section. v0.4.0 adds the
 * Automatic updates switch (default on): on = scheduled checks that
 * download + SHA-verify in the background and bring the installer
 * forward once per version (see AutoUpdateRunner + AutoUpdateLogic);
 * off = the old rule exactly (check + full notice + SHA-verified
 * download only when the user taps). The Android installer always
 * asks the final tap either way. There is no settings form anymore;
 * the connection IS the pairing.
 */
class SettingsActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var tabs: Ui.TabRoot
    private lateinit var connText: TextView
    private lateinit var checkResult: TextView
    private lateinit var updateStatus: TextView
    private lateinit var updateProgress: ProgressBar
    private lateinit var autoNoteText: TextView
    private lateinit var downloadButton: Button
    private var availableUpdate: UpdateInfo? = null

    // Install progress in Settings (v0.4.12): the bar below was
    // driven by the manual download and then hidden the moment the
    // install started — the install itself showed nothing. Now the
    // shared UpdateProgressState drives the same bar through the
    // install phase (and through a background update's phases when
    // Settings happens to be open). The manual download keeps
    // driving the bar itself while it runs (manualDownloadActive).
    private val updateStateHandler = Handler(Looper.getMainLooper())
    @Volatile
    private var manualDownloadActive = false
    private var stateWasActive = false
    private val updateStatePoll = object : Runnable {
        override fun run() {
            if (::updateProgress.isInitialized && !manualDownloadActive) {
                val state = UpdateProgressState
                if (state.phase != UpdateProgressState.Phase.IDLE) {
                    stateWasActive = true
                    updateStatus.text = "${state.label} v${state.versionName}…" +
                        if (state.percent >= 0) " ${state.percent}%" else ""
                    updateProgress.visibility = View.VISIBLE
                    if (state.percent >= 0) {
                        updateProgress.isIndeterminate = false
                        updateProgress.progress = state.percent
                    } else {
                        updateProgress.isIndeterminate = true
                    }
                } else if (stateWasActive) {
                    stateWasActive = false
                    updateProgress.visibility = View.GONE
                    // The outcome (installed / cancelled / failed)
                    // was recorded as the auto note — show it here.
                    refreshAutoNote()
                }
            }
            updateStateHandler.postDelayed(this, 500)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            tabs = tabRoot(Ui.Tab.SETTINGS)
            val col = tabs.column
            col.addView(title("Connection & updates"))

            // Two cards (REDESIGN-DESIGN.md §B.8); all copy and
            // behaviour carried over from the flat section flow.
            val connCard = card()
            connCard.addView(cardTitle("Connection"))
            connText = text("")
            connCard.addView(connText)
            connCard.addView(secondaryButton(
                "Check the connection", iconRes = iconRes("ic_refresh")) { checkConnection() })
            checkResult = text("", 15f)
            connCard.addView(checkResult)
            connCard.addView(secondaryButton("Connect again") {
                startActivity(Intent(this@SettingsActivity, ConnectActivity::class.java))
            })
            connCard.addView(secondaryButton("Disconnect", danger = true) { disconnect() })
            col.addView(connCard)

            val updCard = card()
            updCard.addView(cardTitle("Updates"))
            updCard.addView(text(
                "This app is version ${BuildInfo.VERSION}. With automatic " +
                    "updates on, the app checks for new versions when you " +
                    "open it or bring it back up, and once a night in the " +
                    "background. A new version downloads in the background " +
                    "and its fingerprint is checked; when it's ready, the " +
                    "installer is offered for your Install tap. The installer " +
                    "always asks that final tap — that's Android's rule for " +
                    "apps installed from a file. With automatic updates off, " +
                    "all of that is off: nothing checks or downloads until " +
                    "you tap.", 13f, Ui.DIM))
            val autoSwitch = Switch(this@SettingsActivity).apply {
                text = "Automatic updates"
                textSize = 15f
                setTextColor(Ui.TEXT)
                tintPalette()
                isChecked = settings.updateAutoEnabled
                setOnCheckedChangeListener { _, checked ->
                    settings.updateAutoEnabled = checked
                    // The nightly background check follows the
                    // switch immediately: off cancels its job,
                    // on books it (NightlyUpdateCheck).
                    NightlyUpdateScheduler.apply(this@SettingsActivity, checked)
                }
            }
            updCard.addView(autoSwitch)
            autoNoteText = text("", 14.5f, Ui.AMBER_LIGHT)
            autoNoteText.visibility = View.GONE
            updCard.addView(autoNoteText)
            updateStatus = text("", 15f)
            updCard.addView(updateStatus)
            updateProgress = ProgressBar(
                this@SettingsActivity, null,
                android.R.attr.progressBarStyleHorizontal)
            updateProgress.max = 100
            updateProgress.visibility = View.GONE
            updCard.addView(updateProgress)
            updCard.addView(secondaryButton(
                "Check for updates", iconRes = iconRes("ic_refresh")) { checkForUpdates(manual = true) })
            downloadButton = primaryButton(
                "Download & install update", iconRes("ic_download")) { downloadAndInstall() }
            downloadButton.visibility = View.GONE
            updCard.addView(downloadButton)
            col.addView(updCard)

            // App log (v0.4.5): the app's own record of checks,
            // answers and errors, shareable from here — the way to
            // get logs out of the app when something goes wrong.
            val logCard = card()
            logCard.addView(cardTitle("App log"))
            logCard.addView(text(
                "The app keeps a short log of its checks, answers " +
                    "and errors — no pictures, no passwords. If " +
                    "something goes wrong, share it so the problem " +
                    "can be seen properly.",
                12.5f, Ui.DIM))
            logCard.addView(secondaryButton("Share app log") { shareLog() })
            col.addView(logCard)
            refreshConnection()
            refreshUpdateSection()
            setContentView(tabs.root)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshConnection()
        refreshAutoNote()
        updateStateHandler.removeCallbacks(updateStatePoll)
        updateStateHandler.post(updateStatePoll)
        if (::tabs.isInitialized) {
            val ldb = LearningDb(this)
            val lessons = QueueLogic.waitingCount(ldb.all())
            ldb.close()
            val tdb = TeachDb(this)
            val teach = ProgressLogic.teachCounts(tdb.all()).waiting
            tdb.close()
            tabs.updateBadges(teach, lessons)
        }
    }

    override fun onPause() {
        updateStateHandler.removeCallbacks(updateStatePoll)
        super.onPause()
    }

    /** Send the app log's newest part through the system share
     *  sheet — text only, no file and no storage permission. */
    private fun shareLog() {
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, "Dragon Learner app log")
            putExtra(Intent.EXTRA_TEXT, AppLog.readForShare())
        }
        try {
            startActivity(Intent.createChooser(intent, "Share app log"))
        } catch (e: Exception) {
            Toast.makeText(this, "No app answered the share.", Toast.LENGTH_LONG).show()
        }
    }

    /** The persisted automatic-update failure note, shown where the
     *  update status lives. Written by MainActivity's auto flow. */
    private fun refreshAutoNote() {
        val note = settings.updateAutoNote
        autoNoteText.text = note ?: ""
        autoNoteText.visibility = if (note != null) View.VISIBLE else View.GONE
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
                (settings.lastSyncAt?.let { "\nLast lesson confirmed sent: ${HumanTime.format(it)}" } ?: "")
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
        refreshAutoNote()
        val cached = settings.updateManifestJson?.let { UpdateChecker.parseManifest(it) }
        if (cached != null && UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            availableUpdate = cached
            showAvailableUpdate(cached)
        } else {
            availableUpdate = null
            downloadButton.visibility = View.GONE
            updateStatus.text = "Last checked: ${settings.updateLastChecked?.let { HumanTime.format(it) } ?: "never"} — " +
                "you're on the latest version we know of."
        }
    }

    private fun showAvailableUpdate(info: UpdateInfo) {
        val size = if (info.sizeBytes > 0) " (${info.sizeBytes / 1024} KB download)" else ""
        updateStatus.text = "⬆ Update available: v${info.versionName}$size\n\n" +
            "What's new:\n${info.changelog}\n\nPublished: ${HumanTime.format(info.publishedAt)}"
        downloadButton.visibility = View.VISIBLE
    }

    private fun checkForUpdates(manual: Boolean) {
        if (manual) updateStatus.text = "Checking…"
        thread {
            val result = UpdateChecker.fetchManifestDetailed()
            runOnUiThread {
                settings.updateLastChecked = IsoTime.nowIso()
                settings.updateLastCheckAtMs = System.currentTimeMillis()
                when (result) {
                    is UpdateChecker.FetchResult.Err -> {
                        if (manual) updateStatus.text = result.reason +
                            " (Last checked: ${settings.updateLastChecked?.let { HumanTime.format(it) }}.)"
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
                                "is the newest version (checked ${settings.updateLastChecked?.let { HumanTime.format(it) }})."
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
        manualDownloadActive = true
        updateStatus.text = "Downloading v${info.versionName}… 0%"
        updateProgress.progress = 0
        updateProgress.isIndeterminate = false
        updateProgress.visibility = View.VISIBLE
        thread {
            try {
                val file = UpdateChecker.downloadApk(info, File(cacheDir, "updates")) { pct ->
                    runOnUiThread {
                        updateStatus.text = "Downloading v${info.versionName}… " +
                            if (pct >= 0) "$pct%" else "…"
                        if (pct >= 0) {
                            updateProgress.isIndeterminate = false
                            updateProgress.progress = pct
                        } else {
                            updateProgress.isIndeterminate = true
                        }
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
                    manualDownloadActive = false
                    updateStatus.text = "Download verified ✓ Opening the installer…"
                    if (!UpdateInstaller.install(
                            this@SettingsActivity, file, info.versionName)) {
                        // Session route could not start (v0.4.9): fall
                        // back to the old intent hand-off, as before.
                        // It has no progress — hide the bar.
                        updateProgress.visibility = View.GONE
                        val intent = Intent(Intent.ACTION_VIEW).apply {
                            setDataAndType(ApkProvider.uriFor(file),
                                "application/vnd.android.package-archive")
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(intent)
                    }
                    // On the session route the bar stays up: the
                    // state poll now mirrors the install phase into
                    // it until the session finishes (v0.4.12).
                    downloadButton.isEnabled = true
                }
            } catch (e: Exception) {
                runOnUiThread {
                    manualDownloadActive = false
                    updateProgress.visibility = View.GONE
                    updateStatus.text = "Update download failed: ${e.message}"
                    downloadButton.isEnabled = true
                }
            }
        }
    }
}
