package com.animaldetector.learning

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build

/**
 * Download progress for app updates (v0.4.10): while an update APK
 * is downloading — automatic offer, overnight staging, any path
 * that runs outside the Settings screen — a notification carries
 * the progress bar Android users expect, updated as the bytes
 * land. Before this, the automatic paths downloaded ~3 MB with
 * NO visible progress at all (the download callback was ignored),
 * which looked exactly like nothing happening.
 *
 * Permission-aware in the TeachNotifier pattern: without the
 * notification permission (or on any failure) it quietly does
 * nothing — the Settings screen still shows the manual path's
 * own progress bar and text. The notification is ongoing while
 * the download runs and is always cleared when it ends, however
 * it ends, so it can never sit stuck at some percent forever.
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
        try {
            if (!canPost(context)) return
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= 26) {
                manager.createNotificationChannel(NotificationChannel(
                    CHANNEL_ID, "App updates",
                    NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Progress while an app update downloads"
                })
            }
            val notification = android.app.Notification.Builder(context, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("Dragon Learner")
                .setContentText(
                    "Downloading update v$versionName…" +
                        if (percent >= 0) " $percent%" else "")
                .setProgress(100, if (percent >= 0) percent else 0, percent < 0)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .build()
            manager.notify(NOTIFICATION_ID, notification)
        } catch (e: Exception) {
            // A notification must never break an update download.
            AppLog.log("update", "progress notification failed: ${e.javaClass.simpleName}")
        }
    }

    fun clear(context: Context) {
        try {
            context.getSystemService(NotificationManager::class.java)
                ?.cancel(NOTIFICATION_ID)
        } catch (e: Exception) {
            // Nothing to clear is not an error worth surfacing.
        }
    }
}
