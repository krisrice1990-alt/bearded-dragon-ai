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

    /** True when this install still carries v0.1.x connection settings —
     *  used once to show the "the app changed" explainer (DESIGN.md §4). */
    fun hasLegacySettings(): Boolean =
        !prefs.getString("ha_base_url", null).isNullOrEmpty() ||
            !prefs.getString("mqtt_host", null).isNullOrEmpty()

    var v2IntroShown: Boolean
        get() = prefs.getBoolean("v2_intro_shown", false)
        set(v) = prefs.edit().putBoolean("v2_intro_shown", v).apply()
}
