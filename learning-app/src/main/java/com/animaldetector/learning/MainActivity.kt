package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.concurrent.thread

class MainActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var statusText: TextView
    private lateinit var dotHolder: LinearLayout
    private lateinit var preview: ImageView
    private lateinit var setupHint: TextView
    private lateinit var updateBanner: TextView
    private lateinit var countsText: TextView
    private lateinit var statExamples: TextView
    private lateinit var statToLabel: TextView
    private lateinit var statToSync: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Dragon Learning"))
            col.addView(subtitle("Teach the AI to spot your dragon"))
            updateBanner = banner("", Ui.BLUE)
            updateBanner.visibility = View.GONE
            updateBanner.setOnClickListener {
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            }
            col.addView(updateBanner)
            val statusCard = card()
            dotHolder = LinearLayout(this@MainActivity).apply { orientation = LinearLayout.HORIZONTAL }
            statusText = text("Home Assistant: checking…", 15f)
            dotHolder.addView(View(this@MainActivity).statusDot(Ui.WARN))
            dotHolder.addView(statusText)
            statusCard.addView(dotHolder)
            setupHint = text(
                "No camera picture yet — the app isn't connected to Home Assistant. " +
                    "Tap Settings below, add your Home Assistant address + long-lived token, " +
                    "then use the Test connection button there.",
                14f, Ui.WARN)
            setupHint.visibility = View.GONE
            statusCard.addView(setupHint)
            preview = ImageView(this@MainActivity).apply {
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, dp(220)
                ).apply { setMargins(0, dp(8), 0, dp(4)) }
                scaleType = ImageView.ScaleType.FIT_CENTER
                background = rounded(14, android.graphics.Color.BLACK, null)
            }
            statusCard.addView(preview)
            val stats = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(0, dp(6), 0, 0)
            }
            val s1 = stat("–", "examples"); statExamples = s1.getChildAt(0) as TextView
            val s2 = stat("–", "to label"); statToLabel = s2.getChildAt(0) as TextView
            val s3 = stat("–", "to sync"); statToSync = s3.getChildAt(0) as TextView
            stats.addView(s1); stats.addView(s2); stats.addView(s3)
            statusCard.addView(stats)
            countsText = text("", 12.5f, Ui.DIM)
            statusCard.addView(countsText)
            col.addView(statusCard)
            col.addView(navItem("◉", Ui.ACCENT, "Live view", "Watch & capture from Home Assistant") {
                startActivity(Intent(this@MainActivity, LiveActivity::class.java))
            })
            col.addView(navItem("▣", Ui.BLUE, "Screen capture", "Grab frames while watching in Tapo") {
                startActivity(Intent(this@MainActivity, ScreenCaptureActivity::class.java))
            })
            col.addView(navItem("▤", Ui.PURPLE, "Library", "Outline him & label your captures") {
                startActivity(Intent(this@MainActivity, LibraryActivity::class.java))
            })
            col.addView(navItem("↻", Ui.ORANGE, "Sync", "Send labelled examples to Home Assistant") {
                startActivity(Intent(this@MainActivity, SyncActivity::class.java))
            })
            col.addView(navItem("⚙", Ui.DIM, "Settings", "Connection, sync & updates") {
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            })
            col.addView(primaryButton("Capture a frame") {
                startActivity(Intent(this@MainActivity, LiveActivity::class.java))
            })
            col.addView(text(
                "Learning + data collection only. This app never controls heating, " +
                    "lighting or switches.", 12.5f, Ui.DIM))
            setContentView(scroll)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshStatus()
        refreshCounts()
        publishStatusQuietly()
        checkForUpdateQuietly()
    }

    /**
     * Launch update check (Kris's rule: check on launch + manual, never
     * silent installs). Silent when offline or up to date; when a newer
     * build exists, show a tappable banner and cache the manifest so
     * Settings → Updates shows the full notice + changelog.
     */
    private fun checkForUpdateQuietly() {
        thread {
            val info = UpdateChecker.fetchManifest() ?: return@thread
            settings.updateLastChecked = IsoTime.nowIso()
            if (UpdateChecker.isNewer(info, BuildInfo.VERSION_CODE)) {
                settings.updateManifestJson =
                    "{\"version_name\":\"${info.versionName}\",\"version_code\":${info.versionCode}," +
                        "\"apk_url\":\"${info.apkUrl}\",\"sha256\":\"${info.sha256}\"," +
                        "\"size_bytes\":${info.sizeBytes},\"published_at\":\"${info.publishedAt}\"," +
                        "\"changelog\":\"${info.changelog.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")}\"}"
                runOnUiThread {
                    updateBanner.text = "⬆ Update available: v${info.versionName} — tap to see what's new"
                    updateBanner.visibility = View.VISIBLE
                }
            } else {
                settings.updateManifestJson = null
            }
        }
    }

    private fun refreshCounts() {
        val db = LearningDb(this)
        val total = db.count()
        val pending = db.pendingCount()
        val toLabel = db.all().count { it.verification == Labels.UNCONFIRMED }
        db.close()
        statExamples.text = total.toString()
        statToLabel.text = toLabel.toString()
        statToSync.text = pending.toString()
        countsText.text = settings.lastSyncAt?.let { "Last sync: $it" } ?: "Not synced yet"
    }

    private fun refreshStatus() {
        thread {
            val ha = HaClient(settings)
            val configured = settings.haConfigured()
            val err = if (configured) ha.pingError() else null
            val ok = configured && err == null
            var frame: ByteArray? = null
            var frameError: String? = null
            if (ok) {
                try { frame = ha.fetchSnapshot(settings.cameraEntity) }
                catch (e: Exception) { frameError = e.message }
            }
            runOnUiThread {
                dotHolder.removeViewAt(0)
                dotHolder.addView(with(Ui) { View(this@MainActivity).statusDot(if (ok) Ui.ACCENT else Ui.ERROR) }, 0)
                setupHint.visibility = if (configured) View.GONE else View.VISIBLE
                statusText.text = when {
                    !configured -> "Home Assistant: not set up yet"
                    ok && frame != null -> "Home Assistant: connected, camera answering"
                    ok -> "Home Assistant: connected, camera not answering — ${frameError ?: "unknown error"}"
                    else -> "Home Assistant: $err"
                }
                frame?.let {
                    preview.setImageBitmap(BitmapFactory.decodeByteArray(it, 0, it.size))
                }
            }
        }
    }

    /** Contract: app status is republished on app start (and on every sync). Best-effort, silent. */
    private fun publishStatusQuietly() {
        if (!settings.mqttConfigured()) return
        thread {
            try {
                val db = LearningDb(this)
                val status = ContractJson.statusJson(db.count(), db.pendingCount(), settings.lastSyncAt, BuildInfo.VERSION)
                db.close()
                MqttClient(
                    settings.mqttHost, settings.mqttPort, settings.mqttUseTls,
                    settings.mqttUsername.ifEmpty { null }, settings.mqttPassword.ifEmpty { null }
                ).use { client ->
                    client.connect()
                    client.publishQos1(
                        ContractJson.statusTopic(settings.cameraEntity),
                        status.toByteArray(Charsets.UTF_8), retain = true
                    )
                }
            } catch (e: Exception) {
                // Silent on the home screen; the Sync screen shows real errors.
            }
        }
    }
}
