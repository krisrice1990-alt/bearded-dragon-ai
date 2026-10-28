package com.animaldetector.learning

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.EditText
import android.widget.TextView
import kotlin.concurrent.thread

/**
 * Connect (DESIGN.md §4 screen 1). No forms and no typing of settings:
 * the user opens Home Assistant → the detector → taps "Connect the
 * Dragon Learner app", and the pairing arrives by itself (or is
 * pasted here as a fallback, or scanned from a PC screen by the panel's
 * QR — same payload). The app claims "Connected" ONLY after the
 * detector answers a test message with its filing-test ack.
 */
class ConnectActivity : Activity() {
    private lateinit var settings: SettingsStore
    private lateinit var statusText: TextView
    private lateinit var pasteInput: EditText
    private lateinit var checkButton: android.widget.Button
    private lateinit var pasteButton: android.widget.Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore(this)
        with(Ui) {
            modernWindow()
            val (scroll, col) = rootColumn()
            col.addView(title("Connect"))
            val introCard = card()
            introCard.addView(text(
                "This app does one thing: you take a photo of your pet, outline " +
                    "him, and it sends the photo to the detector in Home Assistant " +
                    "so the AI learns what he looks like.", 15f))
            col.addView(introCard)
            col.addView(sectionTitle("Connect from this phone"))
            val stepsCard = card()
            stepsCard.addView(text(
                "1. Open Home Assistant\n" +
                    "2. Open Bearded Dragon Detector\n" +
                    "3. Tap “Connect the Dragon Learner app”\n\n" +
                    "This app opens by itself, already connected — nothing to type. " +
                    "If someone has Home Assistant open on a computer, the same " +
                    "section shows a code you can scan from there instead.", 15f))
            col.addView(stepsCard)
            statusText = text("", 15f, Ui.PRIMARY)
            col.addView(statusText)
            checkButton = secondaryButton(
                "Check the connection", iconRes = iconRes("ic_refresh")) { verify() }
            col.addView(checkButton)
            col.addView(sectionTitle("Or paste a pairing link"))
            val pasteCard = card()
            pasteCard.addView(text(
                "If tapping the button in Home Assistant didn't open this app, " +
                    "copy the pairing link there and paste it here.", 13.5f, Ui.DIM))
            pasteInput = input("dragonlearning://pair?…")
            pasteCard.addView(pasteInput)
            pasteButton = secondaryButton("Use this link") { usePastedLink() }
            pasteCard.addView(pasteButton)
            col.addView(pasteCard)
            col.addView(secondaryButton("Back") { finish() })
            setContentView(scroll)
        }
        refreshStatus()
        if (intent.getBooleanExtra(EXTRA_VERIFY_NOW, false)) verify()
    }

    private fun refreshStatus() {
        val pairing = settings.pairing()
        statusText.text = when {
            pairing == null -> "Not connected yet."
            else -> "Paired with ${pairing.haLabel}. Tap “Check the connection” " +
                "to make sure the detector answers."
        }
        checkButton.visibility = if (pairing == null) View.GONE else View.VISIBLE
    }

    private fun usePastedLink() {
        val raw = pasteInput.text.toString()
        val pairing = Pairing.fromLink(raw)
        if (pairing == null) {
            statusText.text = "That link couldn't be read. Copy the whole pairing " +
                "link from Home Assistant and paste it again."
            return
        }
        // Store the payload JSON exactly: decode the body if it's a link.
        val json = extractPayloadJson(raw)
        if (json == null || settings.storePairing(json) == null) {
            statusText.text = "That link couldn't be read. Copy the whole pairing " +
                "link from Home Assistant and paste it again."
            return
        }
        pasteInput.text.clear()
        refreshStatus()
        verify()
    }

    private fun extractPayloadJson(raw: String): String? {
        val s = raw.trim()
        if (s.startsWith("{")) return s
        val marker = "?d="
        val idx = s.indexOf(marker)
        val body = if (idx >= 0) {
            var b = s.substring(idx + marker.length)
            val cut = b.indexOfAny(charArrayOf('&', '#', ' ', '\n', '\r', '\t'))
            if (cut >= 0) b = b.substring(0, cut)
            b
        } else s
        return try {
            String(java.util.Base64.getUrlDecoder().decode(body.trim()), Charsets.UTF_8)
        } catch (e: Exception) {
            null
        }
    }

    /** Run the live test: the app only claims Connected on the ack. */
    private fun verify() {
        val pairing = settings.pairing() ?: return
        statusText.text = "Checking — asking the detector to answer a test…"
        checkButton.isEnabled = false
        thread {
            val error = LessonSender.testConnection(pairing)
            runOnUiThread {
                checkButton.isEnabled = true
                statusText.text = if (error == null) {
                    settings.v2IntroShown = true
                    "Connected ✓ — ready to send photos of ${pairing.petDisplay()}."
                } else error
            }
        }
    }

    companion object {
        const val EXTRA_VERIFY_NOW = "verify_now"
    }
}
