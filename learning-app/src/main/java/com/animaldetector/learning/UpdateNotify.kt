package com.animaldetector.learning

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build

/**
 * Progress for app updates, on every phase (v0.4.10 download,
 * v0.4.12 install): while an update APK is downloading — or the
 * verified APK is being prepared and installed by the system —
 * a notification carries the progress bar Android users expect,
 * updated as the work lands, and [UpdateProgressState] mirrors
 * the same numbers for the in-app bars (Home, Settings).
 *
 * Before v0.4.10 the automatic paths downloaded ~3 MB with NO
 * visible progress at all (the download callback was ignored);
 * before v0.4.12 the install phase had no progress anywhere —
 * both looked exactly like nothing happening.
 *
 * Permission-aware in the TeachNotifier pattern: without the
 * notification permission (or on any failure) the notification
 * quietly does nothing — the in-app bars still show the same
 * state. The notification is ongoing while work runs and is
 * always cleared when it ends, however it ends, so it can never
 * sit stuck at some percent forever.
 */
object UpdateProgressNotify {
    private const val CHANNEL_ID = "app_updates"
    private const val NOTIFICATION_ID = 4102

    private fun canPost(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < 33) return true
        return context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
    }

    /** percent 0..100, or -1 when the total size is unknown
     *  (the bar then pulses instead of filling). */
    fun progress(context: Context, versionName: String, percent: Int) {
        if (UpdateProgressState.phase != UpdateProgressState.Phase.DOWNLOADING ||
            UpdateProgressState.versionName != versionName) {
            UpdateProgressState.begin(
                UpdateProgressState.Phase.DOWNLOADING,
                versionName, "Downloading update", percent)
        } else {
            UpdateProgressState.update(percent)
        }
        post(context, versionName, percent, "Downloading update",
            android.R.drawable.stat_sys_download)
    }

    /** The install side (v0.4.12): [label] says which part is
     *  running ("Preparing the install" while the APK is copied
     *  into the install session, "Installing update" while the
     *  system installs it). */
    fun installing(context: Context, versionName: String, percent: Int, label: String) {
        if (UpdateProgressState.phase != UpdateProgressState.Phase.INSTALLING ||
            UpdateProgressState.versionName != versionName) {
            UpdateProgressState.begin(
                UpdateProgressState.Phase.INSTALLING,
                versionName, label, percent)
        } else {
            UpdateProgressState.update(percent, label)
        }
        post(context, versionName, percent, label,
            android.R.drawable.stat_sys_upload)
    }

    private fun post(
        context: Context, versionName: String, percent: Int,
        label: String, icon: Int
    ) {
        try {
            if (!canPost(context)) return
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= 26) {
                manager.createNotificationChannel(NotificationChannel(
                    CHANNEL_ID, "App updates",
                    NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Progress while an app update downloads and installs"
                })
            }
            val notification = android.app.Notification.Builder(context, CHANNEL_ID)
                .setSmallIcon(icon)
                .setContentTitle("Dragon Learner")
                .setContentText(
                    "$label v$versionName…" +
                        if (percent >= 0) " $percent%" else "")
                .setProgress(100, if (percent >= 0) percent else 0, percent < 0)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .build()
            manager.notify(NOTIFICATION_ID, notification)
        } catch (e: Exception) {
            // A notification must never break an update.
            AppLog.log("update", "progress notification failed: ${e.javaClass.simpleName}")
        }
    }

    fun clear(context: Context) {
        UpdateProgressState.clear()
        try {
            context.getSystemService(NotificationManager::class.java)
                ?.cancel(NOTIFICATION_ID)
        } catch (e: Exception) {
            // Nothing to clear is not an error worth surfacing.
        }
    }
}
