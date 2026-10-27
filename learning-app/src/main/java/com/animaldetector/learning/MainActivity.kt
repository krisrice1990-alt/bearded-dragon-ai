package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.view.View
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
            val (scroll, col) = rootColumn()
            col.addView(title("Dragon Learner"))
            col.addView(subtitle(
                if (pairing != null) "Take a photo of ${pairing.petDisplay()}, outline him, send — " +
                    "the AI in Home Assistant learns from it."
                else "Take a photo of your pet, outline him, send — " +
                    "the AI in Home Assistant learns from it."))
            introBanner = banner(
                "Dragon Learner changed: now it just takes a photo, you outline " +
                    "your pet, and it sends the lesson to Home Assistant. Connect it " +
                    "again from Home Assistant (detector → Connect the Dragon " +
                    "Learning app).", Ui.WARN)
            introBanner.visibility = View.GONE
            col.addView(introBanner)
            updateBanner = banner("", Ui.BLUE)
            updateBanner.visibility = View.GONE
            updateBanner.setOnClickListener {
                startActivity(Intent(this@MainActivity, SettingsActivity::class.java))
            }
            col.addView(updateBanner)
            val statusCard = card()
            statusText = text("…", 15f)
            statusCard.addView(statusText)
            queueChip = text("", 14f, Ui.DIM)
            statusCard.addView(queueChip)
            teachChip = text("", 14f, Ui.DIM)
            statusCard.addView(teachChip)
            col.addView(statusCard)
            col.addView(primaryButton(
                "📷 Take a photo of ${pairing?.petDisplay() ?: "your pet"}") { takePhoto() })
            col.addView(primaryButton("🖼 Use a saved picture") { pickSavedPhoto() })
            col.addView(navItem("▤", Ui.PURPLE, "Waiting / Sent", "Photos waiting to send, and the sent ones") {
                startActivity(Intent(this@MainActivity, QueueActivity::class.java))
            })
            col.addView(navItem("?", Ui.ORANGE, "Teach — answer the AI", "Questions the AI is unsure about") {
                startActivity(Intent(this@MainActivity, TeachListActivity::class.java))
            })
            col.addView(navItem("⚙", Ui.DIM, "Connection & updates", "Connection status, re-connect, app updates") {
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
            setContentView(scroll)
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
        checkForUpdateQuietly()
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
                (settings.lastSyncAt?.let { "\nLast lesson confirmed sent: $it" } ?: "")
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

    /** Launch update check (never silent installs): banner → cog screen. */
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

    companion object {
        private const val REQ_CAMERA = 1001
        private const val REQ_PICK = 1002
    }
}
