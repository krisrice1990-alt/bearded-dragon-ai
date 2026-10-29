package com.animaldetector.learning

import android.content.Context
import android.content.SharedPreferences

/**
 * v2 settings: the pairing payload (stored whole, exactly as received
 * from Home Assistant) + update state + last-send time. That's all —
 * the v0.1.x HA address/token, MQTT and Tapo fields are gone; the old
 * keys are abandoned in place in the same prefs file (harmless) and
 * never read again. Secrets live ONLY here: never logged, never
 * written to exports/backups, never hardcoded.
 */
class SettingsStore(context: Context) {
    private val appContext: Context = context.applicationContext
    private val prefs: SharedPreferences =
        context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    /** The raw pairing payload JSON, or null when not paired. */
    var pairingJson: String?
        get() = prefs.getString("pairing_json", null)
        set(v) = prefs.edit().putString("pairing_json", v).apply()

    fun pairing(): Pairing? = pairingJson?.let { Pairing.parseJson(it) }

    fun storePairing(json: String): Pairing? {
        val p = Pairing.parseJson(json) ?: return null
        pairingJson = json
        // Teach wipe hook (prep §5.2): this store is the choke point
        // every pairing call site passes through. A fingerprint
        // CHANGE wipes the teach inbox (its pictures are sealed
        // under the old pairing); re-storing the SAME pairing does
        // not. Lessons are never touched by this.
        try {
            val db = TeachDb(appContext)
            try {
                db.syncFingerprint(TeachLogic.pairingFingerprint(p))
            } finally {
                db.close()
            }
        } catch (e: Exception) {
            // A teach-store hiccup must never break pairing itself.
        }
        return p
    }

    fun clearPairing() {
        prefs.edit().remove("pairing_json").apply()
        // Disconnect wipes teach unconditionally (prep §5.2); the
        // lesson queue + its photos stay, by design.
        try {
            val db = TeachDb(appContext)
            try {
                db.wipeAll()
            } finally {
                db.close()
            }
        } catch (e: Exception) {
            // Same reasoning as storePairing.
        }
    }

    fun isPaired(): Boolean = pairing() != null

    var lastSyncAt: String?
        get() = prefs.getString("last_sync_at", null)
        set(v) = prefs.edit().putString("last_sync_at", v).apply()

    // In-app update state (cog screen → Updates): when the last check
    // ran, and the raw manifest JSON of an available update, if any.
    var updateLastChecked: String?
        get() = prefs.getString("update_last_checked", null)
        set(v) = prefs.edit().putString("update_last_checked", v).apply()
    var updateManifestJson: String?
        get() = prefs.getString("update_manifest_json", null)
        set(v) = prefs.edit().putString("update_manifest_json", v).apply()

    // Automatic updates (v0.4.0): the switch (default ON), the
    // last-check stamp, the once-per-version offer record, and the
    // plain failure note shown in the Settings update area.
    // Decisions live in AutoUpdateLogic (pure, tested).
    var updateAutoEnabled: Boolean
        get() = prefs.getBoolean("update_auto_enabled", true)
        set(v) = prefs.edit().putBoolean("update_auto_enabled", v).apply()

    /** v0.4.7: the notification permission has been asked once
     *  (MainActivity) — a refusal is final in-app; system settings
     *  can still grant it later. */
    var notifyPermissionAsked: Boolean
        get() = prefs.getBoolean("notify_permission_asked", false)
        set(v) = prefs.edit().putBoolean("notify_permission_asked", v).apply()

    /** Epoch millis of the last update CHECK (automatic or manual);
     *  null when no check has ever run. -1 is the stored "never".
     *  Since v0.4.4 this is recorded for the Settings "last checked"
     *  display only — it gates nothing (there is no interval gate). */
    var updateLastCheckAtMs: Long?
        get() = prefs.getLong("update_last_check_ms", -1L).takeIf { it >= 0 }
        set(v) = prefs.edit().putLong("update_last_check_ms", v ?: -1L).apply()

    // Nightly staged update (v0.4.4): the background job downloads a
    // newer version, SHA-256-verifies it, and stages the file under
    // files/update-staged/ for the next open/resume to present.
    // These two keys are the staged record (0 / null = nothing
    // staged); they are the updater's own bookkeeping.
    /** version_code of the staged, verified download (0 = none). */
    var updateStagedVersionCode: Int
        get() = prefs.getInt("update_staged_version_code", 0)
        set(v) = prefs.edit().putInt("update_staged_version_code", v).apply()

    /** The feed manifest (JSON) the staged download was verified
     *  against — presentation re-verifies the staged file against
     *  its sha256 before anything is offered. */
    var updateStagedManifestJson: String?
        get() = prefs.getString("update_staged_manifest_json", null)
        set(v) = prefs.edit().putString("update_staged_manifest_json", v).apply()

    /** The newest version_code whose installer was already brought
     *  forward automatically (0 = none). Persisted BEFORE the intent
     *  fires, so a version never pops twice — even across restarts. */
    var updateOfferedVersionCode: Int
        get() = prefs.getInt("update_offered_version_code", 0)
        set(v) = prefs.edit().putInt("update_offered_version_code", v).apply()

    /** Plain-words note about the last automatic-update failure
     *  (failed download / fingerprint mismatch), shown where the
     *  update status lives in Settings. Null when nothing to say. */
    var updateAutoNote: String?
        get() = prefs.getString("update_auto_note", null)
        set(v) = prefs.edit().putString("update_auto_note", v).apply()

    /** True when this install still carries v0.1.x connection settings —
     *  used once to show the "the app changed" explainer (DESIGN.md §4). */
    fun hasLegacySettings(): Boolean =
        !prefs.getString("ha_base_url", null).isNullOrEmpty() ||
            !prefs.getString("mqtt_host", null).isNullOrEmpty()

    var v2IntroShown: Boolean
        get() = prefs.getBoolean("v2_intro_shown", false)
        set(v) = prefs.edit().putBoolean("v2_intro_shown", v).apply()
}
