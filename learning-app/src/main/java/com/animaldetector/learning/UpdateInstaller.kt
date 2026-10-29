package com.animaldetector.learning

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.os.Handler
import android.os.Looper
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
 *
 * v0.4.12: the install itself shows progress. The copy into the
 * session reports staging progress (to the system, and to the
 * shared [UpdateProgressState] / notification the owner watches),
 * and a session callback mirrors the system's own install
 * progress until the session finishes. Before this, the install
 * phase had no bar anywhere, in any version.
 */
object UpdateInstaller {

    const val ACTION_UPDATE_STATUS = "com.animaldetector.learning.UPDATE_STATUS"

    /**
     * Starts a session install of [apk]. Returns false when the
     * session route could not even start — the caller falls back to
     * the old intent route, as before.
     */
    fun install(context: Context, apk: File, versionName: String = ""): Boolean {
        val appContext = context.applicationContext
        val displayVersion = versionName.ifEmpty {
            apk.name.removePrefix("DragonLearning-v").removeSuffix(".apk")
        }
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
            // The copy into the session, with progress: exact bytes
            // to the system's staging progress, and the same numbers
            // to the owner's progress surfaces.
            val totalBytes = apk.length()
            session.openWrite("package", 0, totalBytes).use { out ->
                apk.inputStream().use { input ->
                    val buf = ByteArray(64 * 1024)
                    var copied = 0L
                    var lastPct = -1
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        copied += n
                        val pct = if (totalBytes > 0) {
                            ((copied * 100) / totalBytes).toInt()
                        } else -1
                        if (pct != lastPct) {
                            lastPct = pct
                            try {
                                session.setStagingProgress(
                                    if (totalBytes > 0) {
                                        copied.toFloat() / totalBytes
                                    } else 0f
                                )
                            } catch (e: Exception) {
                            }
                            UpdateProgressNotify.installing(
                                appContext, displayVersion, pct,
                                "Preparing the install")
                        }
                    }
                }
                session.fsync(out)
            }
            // Mirror the system's own install progress for this
            // session until it finishes; the finish also clears the
            // progress surfaces (the status intent below still
            // carries the result + Android's confirmation prompt).
            val callback = object : PackageInstaller.SessionCallback() {
                override fun onCreated(id: Int) {}
                override fun onBadgingChanged(id: Int) {}
                override fun onActiveChanged(id: Int, active: Boolean) {}
                override fun onProgressChanged(id: Int, progress: Float) {
                    if (id == sessionId) {
                        val pct = (progress * 100).toInt().coerceIn(0, 100)
                        UpdateProgressNotify.installing(
                            appContext, displayVersion, pct, "Installing update")
                    }
                }

                override fun onFinished(id: Int, success: Boolean) {
                    if (id == sessionId) {
                        try {
                            installer.unregisterSessionCallback(this)
                        } catch (e: Exception) {
                        }
                        UpdateProgressNotify.clear(appContext)
                    }
                }
            }
            try {
                installer.registerSessionCallback(
                    callback, Handler(Looper.getMainLooper())
                )
            } catch (e: Exception) {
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
            UpdateProgressNotify.installing(
                appContext, displayVersion, -1, "Installing update")
            session.commit(pending.intentSender)
            AppLog.log("update", "install session committed for ${apk.name} (${apk.length()} bytes)")
            true
        } catch (e: Exception) {
            // A half-written session must be abandoned, not left behind.
            try {
                session?.abandon()
            } catch (e2: Exception) {
            }
            // The session route didn't start, so no session callback
            // will fire to clear the progress — clear it here.
            UpdateProgressNotify.clear(appContext)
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
