package com.animaldetector.learning

import android.app.job.JobParameters
import android.app.job.JobService
import kotlin.concurrent.thread

/**
 * The nightly job's service shell (see NightlyUpdateCheck for the
 * design). The system binds here when the booked night run falls
 * due with network available. Declared in the manifest with
 * android:permission="android.permission.BIND_JOB_SERVICE" — that
 * is the system's bind guard on the service, NOT an app
 * uses-permission; the app still requests exactly three
 * permissions.
 */
class NightlyUpdateJobService : JobService() {

    override fun onStartJob(params: JobParameters?): Boolean {
        // Book tomorrow night FIRST, before any work: whatever
        // happens tonight, the chain stays armed (an app open
        // re-ensures it too, via NightlyUpdateScheduler.apply).
        NightlyUpdateScheduler.scheduleNext(this)
        val settings = SettingsStore(this)
        if (!AutoUpdateLogic.shouldAutoCheck(settings.updateAutoEnabled)) {
            // The switch was turned off after this run was booked:
            // end quietly, and drop the booking just made.
            NightlyUpdateScheduler.apply(this, autoEnabled = false)
            jobFinished(params, false)
            return false
        }
        thread {
            try {
                NightlyUpdateCheck.runOnce(this)
            } catch (e: Exception) {
                // A nightly failure must be silent; the next app
                // open runs a full check anyway.
            }
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters?): Boolean {
        // Constraints went away mid-run: don't ask the system to
        // reschedule — the next night is already booked and the
        // next app open checks immediately.
        return false
    }
}
