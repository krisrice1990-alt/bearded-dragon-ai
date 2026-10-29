package com.animaldetector.learning

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import java.io.File

/**
 * The install step for a downloaded, SHA-verified update APK
 * (v0.4.9). Until now every install in this app went out through an
 * ACTION_VIEW intent — a hand-off with NO result: success, failure
 * and "user tapped Cancel" all looked exactly the same (nothing
 * happened). Same silent failure Small Game Records NL had.
 *
 * This installs through a PackageInstaller session instead. The
 * system reports the outcome back to MainActivity
 * (ACTION_UPDATE_STATUS), which shows Android's confirmation prompt
 * from a real activity when asked, and records the result via
 * [recordResult] so a failure is never silent again. The SHA-256
 * gate stays where it was (the UpdateChecker callers) — this class
 * only ever receives a file that already passed it.
 */
object UpdateInstaller {

    const val ACTION_UPDATE_STATUS = "com.animaldetector.learning.UPDATE_STATUS"

    /**
     * Starts a session install of [apk]. Returns false when the
     * session route could not even start — the caller falls back to
     * the old intent route, as before.
     */
    fun install(context: Context, apk: File): Boolean {
        val installer = context.packageManager.packageInstaller
        // Clear out sessions this app left behind earlier: an
        // interrupted attempt leaves its session active until Android
        // reaps it (about a day), and enough of them make
        // createSession throw "too many active sessions", silently
        // dropping every later attempt back to the fallback route.
        try {
            for (info in installer.mySessions) {
                try {
                    installer.abandonSession(info.sessionId)
                } catch (e: Exception) {
                }
            }
        } catch (e: Exception) {
        }
        var session: PackageInstaller.Session? = null
        return try {
            val params = PackageInstaller.SessionParams(
                PackageInstaller.SessionParams.MODE_FULL_INSTALL
            )
            params.setAppPackageName(context.packageName)
            params.setSize(apk.length())
            val sessionId = installer.createSession(params)
            session = installer.openSession(sessionId)
            session.openWrite("package", 0, apk.length()).use { out ->
                apk.inputStream().use { input -> input.copyTo(out) }
                session.fsync(out)
            }
            val statusIntent = Intent(context, MainActivity::class.java).apply {
                action = ACTION_UPDATE_STATUS
            }
            val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
            } else {
                PendingIntent.FLAG_UPDATE_CURRENT
            }
            val pending = PendingIntent.getActivity(context, sessionId, statusIntent, flags)
            session.commit(pending.intentSender)
            AppLog.log("update", "install session committed for ${apk.name} (${apk.length()} bytes)")
            true
        } catch (e: Exception) {
            // A half-written session must be abandoned, not left behind.
            try {
                session?.abandon()
            } catch (e2: Exception) {
            }
            AppLog.log("update", "install session could not start: ${e.message}")
            false
        } finally {
            try {
                session?.close()
            } catch (e: Exception) {
            }
        }
    }

    /**
     * Records the outcome the system reported, where the user will
     * see it: the Settings update note, plus the app log. Called by
     * MainActivity's status instance, which finishes immediately —
     * the note is what survives.
     */
    fun recordResult(context: Context, status: Int, message: String?) {
        val settings = SettingsStore(context)
        when (status) {
            PackageInstaller.STATUS_SUCCESS -> {
                settings.updateAutoNote = null
                AppLog.log("update", "update installed")
            }
            PackageInstaller.STATUS_FAILURE_ABORTED -> {
                settings.updateAutoNote =
                    "The update was downloaded and verified, but the install " +
                        "was cancelled at Android's prompt, so nothing was " +
                        "installed. When you're ready, open Connection & " +
                        "updates → Updates and tap “Download & install update”."
                AppLog.log("update", "install cancelled by user")
            }
            else -> {
                settings.updateAutoNote =
                    "The update was downloaded and verified, but it did not " +
                        "install" +
                        (if (message.isNullOrBlank()) "." else ": $message") +
                        " You can try again from Connection & updates → Updates."
                AppLog.log("update", "install failed (status $status): $message")
            }
        }
    }
}
