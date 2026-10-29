package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import java.io.File

/**
 * Home: the dashboard — pairing header + status card, then the
 * progress counts (Lessons/Teach stat tiles via ProgressLogic,
 * moved here from the old Progress screen in v0.4.3 when the tab
 * bar became Home / Lessons / Teach / Settings; photo capture
 * moved to the Teach tab at the same time).
 * Also the pairing entry point: the HA panel's Connect button opens
 * this app with a dragonlearning://pair link; the payload is stored
 * here and verified on the Connect screen before anything claims to
 * be connected.
 */
class MainActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var tabs: Ui.TabRoot
    private lateinit var statusText: TextView
    private lateinit var lessonsTiles: LinearLayout
    private lateinit var teachTiles: LinearLayout
    private lateinit var introBanner: TextView
    private lateinit var updateBanner: TextView
    private lateinit var updateProgressBar: ProgressBar
    private val updateProgressHandler = Handler(Looper.getMainLooper())
    private var progressShowing = false
    private var bannerIsProgress = false

    // Update progress on Home (v0.4.12): while an update downloads
    // or installs, the banner carries the phase in words and the
    // bar under it fills. Before this, Home showed nothing during
    // an automatic update — progress lived only in a notification
    // (invisible without the notification permission), and the
    // install phase had no progress anywhere.
    private val updateProgressPoll = object : Runnable {
        override fun run() {
            if (::updateProgressBar.isInitialized) {
                val state = UpdateProgressState
                if (state.phase != UpdateProgressState.Phase.IDLE) {
                    progressShowing = true
                    bannerIsProgress = true
                    updateBanner.text = "${state.label} v${state.versionName}…" +
                        if (state.percent >= 0) " ${state.percent}%" else ""
                    updateBanner.visibility = View.VISIBLE
                    updateProgressBar.visibility = View.VISIBLE
                    if (state.percent >= 0) {
                        updateProgressBar.isIndeterminate = false
                        updateProgressBar.progress = state.percent
                    } else {
                        updateProgressBar.isIndeterminate = true
                    }
                } else if (progressShowing) {
                    progressShowing = false
                    updateProgressBar.visibility = View.GONE
                    // Hide the banner only if it is still showing
                    // progress text — the update-known banner is not
                    // the poll's to hide.
                    if (bannerIsProgress) {
                        bannerIsProgress = false
                        updateBanner.visibility = View.GONE
                    }
                }
            }
            updateProgressHandler.postDelayed(this, 500)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // PackageInstaller result for an in-app update (v0.4.9): this
        // instance only exists to handle the result, so deal with it
        // and close.
        if (intent?.action == UpdateInstaller.ACTION_UPDATE_STATUS) {
            handleUpdateStatus(intent)
            finish()
            return
        }
        settings = SettingsStore(this)
        // v0.4.7: the pile-up notification needs the notification
        // permission on Android 13+. Asked once, here on Home; a
        // refusal is remembered and never re-asked (the system
        // settings can always grant it later).
        if (android.os.Build.VERSION.SDK_INT >= 33 &&
            !settings.notifyPermissionAsked &&
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) !=
                android.content.pm.PackageManager.PERMISSION_GRANTED) {
            settings.notifyPermissionAsked = true
            requestPermissions(
                arrayOf(android.Manifest.permission.POST_NOTIFICATIONS),
                REQ_NOTIFY_PERMISSION)
        }
        handlePairIntent(intent)
        val pairing = settings.pairing()
        with(Ui) {
            modernWindow()
            tabs = tabRoot(Ui.Tab.HOME)
            val col = tabs.column
            // Dashboard header (REDESIGN-DESIGN.md §B.1): glyph chip,
            // app name + tagline, connection pill. The pill says
            // "Paired", never "Connected" — the phone knows it is
            // paired; a live connection is only claimed after the
            // detector answers (the status card / Connect screen).
            val header = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, 0, 0, dp(12))
            }
            val glyphChip = LinearLayout(this@MainActivity).apply {
                gravity = Gravity.CENTER
                background = rounded(12, Ui.CARD, null)
                layoutParams = LinearLayout.LayoutParams(dp(34), dp(34))
            }
            glyphChip.addView(appGlyph(30))
            header.addView(glyphChip)
            val headerTexts = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(10), 0, dp(8), 0)
                layoutParams = LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            headerTexts.addView(semiText("Dragon Learner", 20f))
            headerTexts.addView(text("Teach your detector", 12.5f, Ui.DIM))
            header.addView(headerTexts)
            header.addView(pill(
                if (pairing != null) Ui.MINT else Ui.ERROR,
                if (pairing != null) "Paired" else "Not paired"))
            col.addView(header)
            buildHero(col)
            val introCard = card()
            introCard.addView(cardTitle("Help your detector learn"))
            introCard.addView(text(
                if (pairing != null) "Take a photo of ${pairing.petDisplay()}, outline him, send — " +
                    "the AI in Home Assistant learns from it."
                else "Take a photo of your pet, outline him, send — " +
                    "the AI in Home Assistant learns from it.", 14.5f, Ui.DIM))
            col.addView(introCard)
            introBanner = banner(
                "Dragon Learner changed: now it just takes a photo, you outline " +
                    "your pet, and it sends the lesson to Home Assistant. Connect it " +
                    "again from Home Assistant (detector → Connect the Dragon " +
                    "Learning app).", Ui.WARN)
            introBanner.visibility = View.GONE
            col.addView(introBanner)
            updateBanner = banner("", Ui.AMBER)
            updateBanner.visibility = View.GONE
            updateBanner.setOnClickListener {
                // v0.4.14: the banner only ANNOUNCES an update the
                // automatic check found. Installing is the user's
                // own action — the tap opens Settings, where the
                // "Download & install update" button lives. The
                // banner itself never downloads or installs.
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            }
            col.addView(updateBanner)
            updateProgressBar = ProgressBar(
                this@MainActivity, null,
                android.R.attr.progressBarStyleHorizontal)
            updateProgressBar.max = 100
            updateProgressBar.visibility = View.GONE
            col.addView(updateProgressBar)
            val statusCard = card()
            statusText = text("…", 15f)
            statusCard.addView(statusText)
            col.addView(statusCard)
            // Progress content (v0.4.3): the old Progress screen's
            // Lessons + Teach stat-tile cards live on Home now,
            // below the status card — same ProgressLogic counts over
            // the same stored records, same honesty caption. (Its
            // Connection card did NOT move: that information already
            // lives in the status card above and in Settings.)
            val lessonsCard = card()
            lessonsCard.addView(cardTitle("Lessons"))
            lessonsTiles = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.VERTICAL
            }
            lessonsCard.addView(lessonsTiles)
            lessonsCard.addView(text(
                "“Filed” counts lessons the detector confirmed. This phone " +
                    "keeps them listed for 7 days, so it isn't a lifetime total.",
                12.5f, Ui.DIM))
            col.addView(lessonsCard)
            val teachCard = card()
            teachCard.addView(cardTitle("Teach"))
            teachTiles = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.HORIZONTAL
            }
            teachCard.addView(teachTiles)
            col.addView(teachCard)
            if (pairing == null) {
                col.addView(primaryButton("Connect to Home Assistant") {
                    startActivity(Intent(this@MainActivity, ConnectActivity::class.java))
                })
            }
            col.addView(text(
                "Learning only. This app never controls heating, lighting or switches.",
                12.5f, Ui.DIM))
            setContentView(tabs.root)
        }
        registerNetworkCallback()
        if (pairing == null) {
            startActivity(Intent(this, ConnectActivity::class.java))
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handlePairIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        refreshHome()
        // Scheduled update check (v0.4.4): the ONE entry point lives
        // in AutoUpdateRunner and is also fired by LearningApp on
        // every foreground return, on any screen; this call covers
        // cold start and returns to Home, and registers the banner
        // as the surface for a known update while Home is up.
        AutoUpdateRunner.updateKnownListener = { info ->
            runOnUiThread { showUpdateBanner(info) }
        }
        updateProgressHandler.removeCallbacks(updateProgressPoll)
        updateProgressHandler.post(updateProgressPoll)
        AutoUpdateRunner.evaluate(this)
        // Auto-send on app open (offline queue drains itself).
        SendRunner.kick(this) { refreshHome() }
        // Same for the teach inbox: a bounded sync session per kick.
        TeachRunner.kick(this) { refreshHome() }
    }

    override fun onPause() {
        // Home is no longer the surface for a known update; a check
        // that lands later still leaves the cached manifest, which
        // the next resume (or Settings) surfaces.
        AutoUpdateRunner.updateKnownListener = null
        updateProgressHandler.removeCallbacks(updateProgressPoll)
        super.onPause()
    }

    /** Store a pairing delivered by the panel button/link, then verify it. */
    @Suppress("DEPRECATION")
    private fun handleUpdateStatus(intent: Intent) {
        val statusCode = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, -999)
        when (statusCode) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val confirm = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)
                if (confirm != null) {
                    // Launch Android's confirmation from THIS activity —
                    // launching it from the application context is the
                    // pattern behind the prompt silently never appearing.
                    try {
                        startActivity(confirm)
                    } catch (e: Exception) {
                        Toast.makeText(this, "Update is ready — open Connection & updates → Updates to install it.", Toast.LENGTH_LONG).show()
                    }
                } else {
                    Toast.makeText(this, "Update is ready — open Connection & updates → Updates to install it.", Toast.LENGTH_LONG).show()
                }
            }
            PackageInstaller.STATUS_SUCCESS -> {
                UpdateInstaller.recordResult(this, statusCode, null)
                Toast.makeText(this, "Update installed.", Toast.LENGTH_LONG).show()
            }
            else -> {
                val why = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)
                UpdateInstaller.recordResult(this, statusCode, why)
                Toast.makeText(
                    this,
                    "Update did not install" + (if (why.isNullOrBlank()) "." else ": $why"),
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    private fun handlePairIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_VIEW) return
        val uri: Uri = intent.data ?: return
        if (uri.scheme != "dragonlearning" || uri.host != "pair") return
        val link = uri.toString()
        if (Pairing.fromLink(link) == null) {
            // A malformed link shouldn't crash the home screen; the
            // Connect screen's paste path reports parse failures.
            return
        }
        // Keep the payload JSON exactly as received for storage.
        val body = uri.getQueryParameter("d") ?: return
        val json = try {
            String(java.util.Base64.getUrlDecoder().decode(body), Charsets.UTF_8)
        } catch (e: Exception) {
            return
        }
        if (settings.storePairing(json) != null) {
            startActivity(Intent(this, ConnectActivity::class.java).apply {
                putExtra(ConnectActivity.EXTRA_VERIFY_NOW, true)
            })
        }
    }

    /** The launcher foreground art as an ImageView (loaded by name). */
    private fun appGlyph(sizeDp: Int): ImageView = with(Ui) {
        ImageView(this@MainActivity).apply {
            val res = resources.getIdentifier(
                "ic_launcher_foreground", "mipmap", packageName)
            if (res != 0) {
                @Suppress("DEPRECATION") setImageDrawable(getDrawable(res))
            }
            scaleType = ImageView.ScaleType.CENTER_INSIDE
            layoutParams = LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp))
        }
    }

    /**
     * The Home hero (REDESIGN-DESIGN.md §B.1 hero rule): the mockup's
     * hero is a stock photo; this app has no such asset and must not
     * fake one. So: the user's OWN newest lesson photo whose file is
     * still on disk (filed rows give up their files at ack time, so
     * the hero falls back by itself once everything is filed) — else
     * a colour-block brand hero.
     */
    private fun buildHero(col: LinearLayout) {
        val db = LearningDb(this)
        val heroRow = db.all().firstOrNull { File(it.imagePath).isFile }
        db.close()
        with(Ui) {
            val bmp = heroRow?.let { PhotoPrep.decodeForDisplay(File(it.imagePath), 1024) }
            if (bmp != null) {
                col.addView(ImageView(this@MainActivity).apply {
                    setImageBitmap(bmp)
                    scaleType = ImageView.ScaleType.CENTER_CROP
                    clipToOutline = true
                    outlineProvider = roundOutline(24)
                    layoutParams = LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, dp(190)
                    ).apply { setMargins(0, dp(4), 0, dp(10)) }
                })
                return
            }
            val block = LinearLayout(this@MainActivity).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                background = rounded(24, Ui.CARD)
                setPadding(dp(16), dp(18), dp(16), dp(18))
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { setMargins(0, dp(4), 0, dp(10)) }
            }
            block.addView(appGlyph(72))
            block.addView(title("Dragon Learner").apply { gravity = Gravity.CENTER })
            block.addView(text("Teach your detector", 12.5f, Ui.DIM).apply {
                gravity = Gravity.CENTER
            })
            col.addView(block)
        }
    }

    private fun refreshHome() {
        val pairing = settings.pairing()
        val db = LearningDb(this)
        val rows = db.all()
        val waiting = QueueLogic.waitingCount(rows)
        // Acked rows that aged out leave the list (their files were
        // already deleted when the ack landed).
        val now = System.currentTimeMillis()
        rows.filter { QueueLogic.isAgedOutAcked(it, now) }.forEach { db.delete(it.id) }
        // The progress tiles count the post-cleanup rows, exactly
        // as the old Progress screen did.
        val lessonRows = db.all()
        db.close()
        statusText.text = when {
            pairing == null -> "Not connected yet — open Home Assistant, open the " +
                "detector, and tap “Connect the Dragon Learner app”."
            else -> "Connected to ${pairing.haLabel}" +
                (settings.lastSyncAt?.let { "\nLast lesson confirmed sent: ${HumanTime.format(it)}" } ?: "")
        }
        val tdb = TeachDb(this)
        val teachRows = tdb.all()
        // The detector's own waiting total rides every check; when
        // it is known, IT is the number shown (badge + Home tile), so
        // the phone tells the same story as the panel. The phone's
        // own row count is only the pre-first-check fallback.
        val teachTotal = tdb.queueTotals()?.awaiting
        tdb.close()
        val teachWaiting = teachRows.count {
            !it.withdrawn && it.state == TeachState.READY
        }
        renderProgress(lessonRows, teachRows, teachTotal)
        if (::tabs.isInitialized) tabs.updateBadges(teachTotal ?: teachWaiting, waiting)
        if (!settings.v2IntroShown && settings.pairing() == null &&
            (settings.hasLegacySettings())) {
            introBanner.visibility = View.VISIBLE
        } else {
            introBanner.visibility = View.GONE
        }
        if (settings.pairing() != null) settings.v2IntroShown = true
    }

    /**
     * The progress stat tiles (moved from the old Progress screen,
     * v0.4.3): live counts from this phone's own queues via the
     * same pure ProgressLogic, over the same stored records —
     * nothing about the data changed, only where it is shown.
     */
    private fun renderProgress(lessonRows: List<Example>, teachRows: List<TeachQuestion>,
                               teachTotal: Int? = null) {
        val lessons = ProgressLogic.lessonCounts(lessonRows)
        val teach = ProgressLogic.teachCounts(teachRows)
        with(Ui) {
            lessonsTiles.removeAllViews()
            val row1 = tileRow()
            row1.addView(stat(lessons.waiting.toString(), "Waiting to send",
                iconRes("ic_clock"), Ui.AMBER))
            row1.addView(stat(lessons.sent.toString(), "Sent — awaiting confirmation",
                iconRes("ic_send"), Ui.AMBER))
            lessonsTiles.addView(row1)
            val row2 = tileRow()
            row2.addView(stat(lessons.filed.toString(), "Filed ✓",
                iconRes("ic_check"), Ui.SUCCESS))
            row2.addView(stat(lessons.failed.toString(), "Failed",
                iconRes("ic_alert"), Ui.ERROR))
            lessonsTiles.addView(row2)

            teachTiles.removeAllViews()
            teachTiles.addView(stat((teachTotal ?: teach.waiting).toString(), "Questions waiting for you",
                iconRes("ic_teach"), Ui.PRIMARY))
            teachTiles.addView(stat(teach.onTheirWay.toString(), "Answers on their way",
                iconRes("ic_send"), Ui.AMBER))
            teachTiles.addView(stat(teach.failed.toString(), "Answers failed",
                iconRes("ic_alert"), Ui.ERROR))
        }
    }

    private fun tileRow(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
    }

    /** Auto-send when the network comes back while the app is open. */
    private fun registerNetworkCallback() {
        try {
            val cm = getSystemService(ConnectivityManager::class.java) ?: return
            cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    SendRunner.kick(this@MainActivity) { refreshHome() }
                    TeachRunner.kick(this@MainActivity) { refreshHome() }
                }
            })
        } catch (e: Exception) {
            // No callback: app-open and manual Send still cover sending.
        }
    }

    private fun showUpdateBanner(info: UpdateInfo) {
        bannerIsProgress = false
        updateBanner.text = "⬆ Update available: v${info.versionName} — tap to install in Settings"
        updateBanner.visibility = View.VISIBLE
    }

    companion object {
        /** v0.4.7: the one notification-permission request code. */
        private const val REQ_NOTIFY_PERMISSION = 3101
    }
}
