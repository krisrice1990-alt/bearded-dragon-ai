package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File
import java.util.UUID
import kotlin.concurrent.thread

/**
 * Home (DESIGN.md §4 screen 2): one job — "Take a photo of <pet>".
 * Also the pairing entry point: the HA panel's Connect button opens
 * this app with a dragonlearning://pair link; the payload is stored
 * here and verified on the Connect screen before anything claims to
 * be connected.
 */
class MainActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var tabs: Ui.TabRoot
    private lateinit var statusText: TextView
    private lateinit var queueChip: TextView
    private lateinit var teachChip: TextView
    private lateinit var introBanner: TextView
    private lateinit var updateBanner: TextView

    private var pendingPhotoFile: File? = null
    private var pendingPhotoId: String? = null

    // Camera and picker results come back through onActivityResult:
    // the AndroidX Activity Result API is off-limits in this app.
    @Deprecated("framework pattern (no AndroidX in this app)")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        when (requestCode) {
            REQ_CAMERA -> onCameraResult(resultCode)
            REQ_PICK -> onPickResult(resultCode, data)
        }
    }

    private fun onCameraResult(resultCode: Int) {
        val file = pendingPhotoFile
        val id = pendingPhotoId
        pendingPhotoFile = null; pendingPhotoId = null
        if (resultCode != RESULT_OK || file == null || id == null) {
            file?.delete()
            return
        }
        if (!file.isFile || file.length() == 0L) {
            file.delete()
            statusText.text = "The camera didn't give us a photo — try again."
            return
        }
        openOutline(file, id)
    }

    /**
     * A saved picture joins the flow here: copy its bytes into the
     * app's own photos dir under a fresh event id (the same place +
     * name the camera path uses), prove it decodes as an image, then
     * open the same Outline screen. Cancel = stay quietly; an
     * unreadable pick = one plain message, nothing queued.
     */
    private fun onPickResult(resultCode: Int, data: Intent?) {
        val uri = data?.data
        if (PickedPhoto.route(resultCode == RESULT_OK, uri != null) != PickedPhoto.Route.IMPORT) {
            return
        }
        val id = UUID.randomUUID().toString()
        val dir = File(filesDir, "photos").apply { mkdirs() }
        val file = File(dir, "$id.jpg")
        thread {
            var copied = 0L
            try {
                val input = contentResolver.openInputStream(uri!!)
                if (input != null) copied = PickedPhoto.copyTo(input, file)
            } catch (e: Exception) {
                copied = 0L
            }
            var decodable = false
            if (copied > 0L) {
                val bmp = PhotoPrep.decodeForDisplay(file)
                decodable = bmp != null
                bmp?.recycle()
            }
            val accept = PickedPhoto.accept(copied, decodable)
            runOnUiThread {
                if (accept == PickedPhoto.Accept.OK) {
                    openOutline(file, id)
                } else {
                    file.delete()
                    statusText.text =
                        "That file couldn't be read as a picture — pick another one."
                }
            }
        }
    }

    /** The one door into Outline, shared by camera and saved pictures. */
    private fun openOutline(file: File, id: String) {
        startActivity(Intent(this, OutlineActivity::class.java).apply {
            putExtra(OutlineActivity.EXTRA_PHOTO_PATH, file.absolutePath)
            putExtra(OutlineActivity.EXTRA_EVENT_ID, id)
        })
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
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
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            }
            col.addView(updateBanner)
            val statusCard = card()
            statusText = text("…", 15f)
            statusCard.addView(statusText)
            col.addView(statusCard)
            col.addView(primaryButton(
                "Take a photo of ${pairing?.petDisplay() ?: "your pet"}",
                iconRes("ic_camera")) { takePhoto() })
            col.addView(secondaryButton(
                "Use a saved picture", iconRes = iconRes("ic_images")) { pickSavedPhoto() })
            // The old status-card chip lines live on as the nav
            // rows' subtitles (navItem's tag is its subtitle view);
            // refreshHome() fills them exactly as before.
            val queueRow = navItem(iconRes("ic_queue"), Ui.AMBER, "Waiting / Sent", "") {
                startActivity(Intent(this@MainActivity, QueueActivity::class.java))
            }
            queueChip = queueRow.tag as TextView
            col.addView(queueRow)
            val teachRow = navItem(iconRes("ic_teach"), Ui.PRIMARY, "Teach — answer the AI", "") {
                startActivity(Intent(this@MainActivity, TeachListActivity::class.java))
            }
            teachChip = teachRow.tag as TextView
            col.addView(teachRow)
            col.addView(navItem(iconRes("ic_settings"), Ui.DIM, "Connection & updates", "Connection status, re-connect, app updates") {
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            })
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
        runScheduledUpdateCheck()
        // Auto-send on app open (offline queue drains itself).
        SendRunner.kick(this) { refreshHome() }
        // Same for the teach inbox: a bounded sync session per kick.
        TeachRunner.kick(this) { refreshHome() }
    }

    /** Store a pairing delivered by the panel button/link, then verify it. */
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

    private fun takePhoto() {
        val id = UUID.randomUUID().toString()
        val dir = File(filesDir, "photos").apply { mkdirs() }
        val file = File(dir, "$id.jpg")
        pendingPhotoFile = file
        pendingPhotoId = id
        val intent = Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
            putExtra(MediaStore.EXTRA_OUTPUT, ApkProvider.photoUriFor(file))
            addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, REQ_CAMERA)
        } catch (e: Exception) {
            pendingPhotoFile = null; pendingPhotoId = null
            statusText.text = "No camera app answered — Android couldn't open the camera."
        }
    }

    /**
     * Open the SYSTEM photo picker — the Android 13+ photo picker
     * (MediaStore.ACTION_PICK_IMAGES, the same one the AndroidX
     * PickVisualMedia contract launches; this app is framework-only),
     * with the system GET_CONTENT picker as the older-device
     * fallback. The picker grants read access to the one picked item,
     * so no storage permission is needed or asked for.
     */
    private fun pickSavedPhoto() {
        val intent = when (PickedPhoto.pickerKind(Build.VERSION.SDK_INT)) {
            PickedPhoto.PickerKind.PHOTO_PICKER ->
                Intent(MediaStore.ACTION_PICK_IMAGES).apply { type = "image/*" }
            PickedPhoto.PickerKind.GET_CONTENT ->
                Intent(Intent.ACTION_GET_CONTENT).apply {
                    type = "image/*"
                    addCategory(Intent.CATEGORY_OPENABLE)
                }
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, REQ_PICK)
        } catch (e: Exception) {
            statusText.text = "No photo picker answered — Android couldn't open one."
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
        db.close()
        statusText.text = when {
            pairing == null -> "Not connected yet — open Home Assistant, open the " +
                "detector, and tap “Connect the Dragon Learner app”."
            else -> "Connected to ${pairing.haLabel}" +
                (settings.lastSyncAt?.let { "\nLast lesson confirmed sent: ${HumanTime.format(it)}" } ?: "")
        }
        queueChip.text = when {
            waiting > 0 -> "$waiting waiting to send"
            pairing != null -> "Nothing waiting to send"
            else -> ""
        }
        val tdb = TeachDb(this)
        val teachWaiting = tdb.all().count {
            !it.withdrawn && it.state == TeachState.READY
        }
        tdb.close()
        teachChip.text = when {
            pairing == null -> ""
            teachWaiting == 1 -> "1 question waiting for your answer"
            teachWaiting > 1 -> "$teachWaiting questions waiting for your answer"
            else -> ""
        }
        if (::tabs.isInitialized) tabs.updateBadges(teachWaiting, waiting)
        if (!settings.v2IntroShown && settings.pairing() == null &&
            (settings.hasLegacySettings())) {
            introBanner.visibility = View.VISIBLE
        } else {
            introBanner.visibility = View.GONE
        }
        if (settings.pairing() != null) settings.v2IntroShown = true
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

    /**
     * Scheduled update check (v0.4.0): runs on app start, and again
     * when the app is opened at least 6 h after the last check
     * (AutoUpdateLogic.shouldCheck; the manual Settings check ignores
     * the gap). With automatic updates ON, a newer version is
     * downloaded in the background, SHA-256-verified, and the
     * installer is brought forward ONCE per version. With it OFF
     * this is the old quiet check exactly: banner → cog screen, and
     * nothing downloads by itself.
     */
    private fun runScheduledUpdateCheck() {
        val now = System.currentTimeMillis()
        if (!AutoUpdateLogic.shouldCheck(settings.updateLastCheckAtMs, now)) {
            // Inside the gap: still surface an already-known update.
            showCachedUpdateBanner()
            return
        }
        settings.updateLastCheckAtMs = now
        thread {
            val info = UpdateChecker.fetchManifest() ?: return@thread
            settings.updateLastChecked = IsoTime.nowIso()
            if (!UpdateChecker.isNewer(info, BuildInfo.VERSION_CODE)) {
                settings.updateManifestJson = null
                return@thread
            }
            settings.updateManifestJson = manifestJsonOf(info)
            when (AutoUpdateLogic.decideOffer(
                settings.updateAutoEnabled, info, BuildInfo.VERSION_CODE,
                settings.updateOfferedVersionCode)) {
                is AutoUpdateLogic.OfferDecision.Offer ->
                    autoDownloadAndOffer(info)
                AutoUpdateLogic.OfferDecision.None ->
                    runOnUiThread { showUpdateBanner(info) }
            }
        }
    }

    private fun showCachedUpdateBanner() {
        val cached = settings.updateManifestJson
            ?.let { UpdateChecker.parseManifest(it) } ?: return
        if (UpdateChecker.isNewer(cached, BuildInfo.VERSION_CODE)) {
            showUpdateBanner(cached)
        }
    }

    private fun showUpdateBanner(info: UpdateInfo) {
        updateBanner.text = "⬆ Update available: v${info.versionName} — tap to see what's new"
        updateBanner.visibility = View.VISIBLE
    }

    /**
     * The automatic offer, on the check's background thread. Only a
     * SHA-verified download may fire the installer —
     * AutoUpdateLogic.installDecision is the gate, and the offered
     * record is persisted BEFORE the intent fires (a version never
     * pops twice, even across restarts). Any failure writes a plain
     * note into the Settings update area and waits for a later
     * scheduled check; nothing nags in a loop.
     */
    private fun autoDownloadAndOffer(info: UpdateInfo) {
        if (android.os.Build.VERSION.SDK_INT >= 26 &&
            !packageManager.canRequestPackageInstalls()) {
            // Android's one-time per-app install permission isn't
            // granted yet: don't download, don't record the offer —
            // leave the note and the manual path finishes the setup.
            settings.updateAutoNote =
                "Automatic updates found v${info.versionName}, but Android " +
                    "needs you to allow installs from this app once before " +
                    "it can be brought to you. Open Connection & updates → " +
                    "Updates and tap “Download & install update” — Android " +
                    "will show the permission. Nothing was downloaded."
            return
        }
        try {
            val file = UpdateChecker.downloadApk(info, File(cacheDir, "updates")) {}
            val actual = UpdateChecker.sha256Hex(file)
            if (!AutoUpdateLogic.installDecision(
                    info, BuildInfo.VERSION_CODE,
                    settings.updateOfferedVersionCode, actual)) {
                file.delete()
                settings.updateAutoNote =
                    "An automatic update to v${info.versionName} was downloaded, " +
                        "but it didn't match the fingerprint (SHA-256) in the " +
                        "update feed, so it was deleted and NOT installed. " +
                        "The next automatic check will try again."
                return
            }
            settings.updateOfferedVersionCode = AutoUpdateLogic.recordOffered(
                settings.updateOfferedVersionCode, info.versionCode)
            settings.updateAutoNote = null
            runOnUiThread {
                val intent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(ApkProvider.uriFor(file),
                        "application/vnd.android.package-archive")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                try {
                    startActivity(intent)
                } catch (e: Exception) {
                    // The banner → Settings path still offers it manually.
                }
            }
        } catch (e: Exception) {
            settings.updateAutoNote =
                "An automatic update to v${info.versionName} couldn't be " +
                    "downloaded (${e.message ?: "connection lost"}). Nothing " +
                    "was installed; the next automatic check will try again."
        }
    }

    private fun manifestJsonOf(info: UpdateInfo): String =
        "{\"version_name\":\"${info.versionName}\",\"version_code\":${info.versionCode}," +
            "\"apk_url\":\"${info.apkUrl}\",\"sha256\":\"${info.sha256}\"," +
            "\"size_bytes\":${info.sizeBytes},\"published_at\":\"${info.publishedAt}\"," +
            "\"changelog\":\"${info.changelog.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")}\"}"

    companion object {
        private const val REQ_CAMERA = 1001
        private const val REQ_PICK = 1002
    }
}
