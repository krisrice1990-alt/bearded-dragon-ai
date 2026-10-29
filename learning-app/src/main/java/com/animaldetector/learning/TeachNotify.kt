package com.animaldetector.learning

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build

/**
 * The teach pile-up notification (v0.4.7): when a sync run leaves
 * a pile of unanswered questions, one notification says so, with
 * the count — the nudge to teach in spare minutes.
 *
 * HONEST LIMIT: this app has no always-on connection — sync runs
 * happen while the app is in use (TeachRunner). The notification
 * is posted when a run finishes, so it is a reminder that OUTLIVES
 * the visit ("you left 40 questions waiting"), never a live alarm
 * the moment a question arrives at the detector. It re-posts only
 * when the waiting count changes, and clears when the pile is
 * worked down under the threshold or the Teach list is opened.
 */
object TeachNotify {

    /** A pile worth nudging about. Small numbers are the normal
     *  drip of unsure frames; ten or more is a backlog. */
    const val PILE_UP_THRESHOLD = 10

    /** Post (or refresh) the notification? Only at/over the
     *  threshold, and only when the count differs from the last
     *  posted one — a re-check that changes nothing stays silent. */
    fun shouldPost(waiting: Int, lastPosted: Int): Boolean =
        waiting >= PILE_UP_THRESHOLD && waiting != lastPosted

    /** Clear a posted notification? Once the pile drops under the
     *  threshold it is no longer a pile-up. */
    fun shouldClear(waiting: Int, lastPosted: Int): Boolean =
        lastPosted >= 0 && waiting < PILE_UP_THRESHOLD

    fun notificationText(waiting: Int): String =
        "$waiting teach questions are waiting"
}

/** The Android half: channel, posting, clearing. Every entry point
 *  is permission-aware — without the notification permission (or
 *  on any failure) it does nothing and says nothing; the in-app
 *  counts carry the same information. */
object TeachNotifier {
    private const val CHANNEL_ID = "teach_questions"
    private const val NOTIFICATION_ID = 4101

    private fun canPost(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < 33) return true
        return context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
    }

    fun post(context: Context, waiting: Int) {
        try {
            if (!canPost(context)) return
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= 26) {
                manager.createNotificationChannel(NotificationChannel(
                    CHANNEL_ID, "Teach questions",
                    NotificationManager.IMPORTANCE_DEFAULT).apply {
                    description = "A nudge when teach questions pile up"
                })
            }
            val intent = Intent(context, TeachListActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            val pending = PendingIntent.getActivity(
                context, 0, intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            val notification = android.app.Notification.Builder(context, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_notify_chat)
                .setContentTitle("Dragon Learner")
                .setContentText(TeachNotify.notificationText(waiting))
                .setNumber(waiting)
                .setContentIntent(pending)
                .setAutoCancel(true)
                .build()
            manager.notify(NOTIFICATION_ID, notification)
        } catch (e: Exception) {
            // A notification must never break a sync run.
            AppLog.log("teach", "pile-up notification failed: ${e.javaClass.simpleName}")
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
