package com.animaldetector.learning

import android.app.Activity
import android.app.Application
import android.os.Bundle

/**
 * The Application object exists for exactly one job (v0.4.4):
 * noticing when the app comes back to the foreground and evaluating
 * a scheduled update check ([AutoUpdateRunner.evaluate]).
 *
 * Started-activity counting is the framework-only way to see the
 * background→foreground transition: when the count rises 0→1 the
 * app was just opened or brought back up, whatever screen the user
 * returns to. Moving between the app's own screens never drops the
 * count to 0 (the next screen starts before the previous one
 * stops), and even if a transition did dip to 0 (e.g. rotation),
 * the evaluation is harmless: AutoUpdateLogic's switch-only gate
 * and the runner's in-flight guard keep it to one check at a time.
 *
 * The nightly background check is NOT scheduled here — it is a
 * JobScheduler job kept in step with the switch by
 * AutoUpdateRunner.evaluate (see NightlyUpdateCheck).
 */
class LearningApp : Application() {

    private var startedActivities = 0

    override fun onCreate() {
        super.onCreate()
        // v0.4.5: the app's own log (AppLog) — starts here so every
        // later line, crash included, has somewhere to land.
        AppLog.init(this)
        AppLog.installCrashHandler()
        AppLog.log("app", "Dragon Learner ${BuildInfo.VERSION} started")
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityStarted(activity: Activity) {
                if (startedActivities == 0) {
                    AutoUpdateRunner.evaluate(this@LearningApp)
                }
                startedActivities++
            }

            override fun onActivityStopped(activity: Activity) {
                startedActivities--
            }

            override fun onActivityCreated(activity: Activity, state: Bundle?) {}
            override fun onActivityResumed(activity: Activity) {}
            override fun onActivityPaused(activity: Activity) {}
            override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }
}
