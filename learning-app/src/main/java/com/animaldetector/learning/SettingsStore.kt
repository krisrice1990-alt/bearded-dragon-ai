package com.animaldetector.learning

import android.content.Context
import android.content.SharedPreferences

/**
 * All connection settings in app-private SharedPreferences.
 * Secrets (HA token, MQTT password, Tapo camera-account password) live ONLY
 * here: never logged, never written to exports/backups, never hardcoded.
 */
class SettingsStore(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    var haBaseUrl: String
        get() = prefs.getString("ha_base_url", "") ?: ""
        set(v) = prefs.edit().putString("ha_base_url", normalizeHaUrl(v)).apply()
    var haToken: String
        get() = prefs.getString("ha_token", "") ?: ""
        set(v) = prefs.edit().putString("ha_token", v.trim()).apply()
    var cameraEntity: String
        get() = prefs.getString("camera_entity", "camera.terrarium") ?: "camera.terrarium"
        set(v) = prefs.edit().putString("camera_entity", v.trim()).apply()

    var mqttHost: String
        get() = prefs.getString("mqtt_host", "") ?: ""
        set(v) = prefs.edit().putString("mqtt_host", v.trim()).apply()
    var mqttPort: Int
        get() = prefs.getInt("mqtt_port", 1883)
        set(v) = prefs.edit().putInt("mqtt_port", v).apply()
    var mqttUseTls: Boolean
        get() = prefs.getBoolean("mqtt_tls", false)
        set(v) = prefs.edit().putBoolean("mqtt_tls", v).apply()
    var mqttUsername: String
        get() = prefs.getString("mqtt_user", "") ?: ""
        set(v) = prefs.edit().putString("mqtt_user", v).apply()
    var mqttPassword: String
        get() = prefs.getString("mqtt_pass", "") ?: ""
        set(v) = prefs.edit().putString("mqtt_pass", v).apply()

    var tapoIp: String
        get() = prefs.getString("tapo_ip", "") ?: ""
        set(v) = prefs.edit().putString("tapo_ip", v.trim()).apply()
    var tapoUser: String
        get() = prefs.getString("tapo_user", "") ?: ""
        set(v) = prefs.edit().putString("tapo_user", v).apply()
    var tapoPass: String
        get() = prefs.getString("tapo_pass", "") ?: ""
        set(v) = prefs.edit().putString("tapo_pass", v).apply()

    var modelName: String
        get() = prefs.getString("model_name", "bearded_dragon.onnx") ?: "bearded_dragon.onnx"
        set(v) = prefs.edit().putString("model_name", v.trim()).apply()
    var modelVersion: String
        get() = prefs.getString("model_version", "v1") ?: "v1"
        set(v) = prefs.edit().putString("model_version", v.trim()).apply()

    var lastSyncAt: String?
        get() = prefs.getString("last_sync_at", null)
        set(v) = prefs.edit().putString("last_sync_at", v).apply()

    // In-app update state (Settings → Updates): when the last check ran,
    // and the raw manifest JSON of an available update, if any.
    var updateLastChecked: String?
        get() = prefs.getString("update_last_checked", null)
        set(v) = prefs.edit().putString("update_last_checked", v).apply()
    var updateManifestJson: String?
        get() = prefs.getString("update_manifest_json", null)
        set(v) = prefs.edit().putString("update_manifest_json", v).apply()

    // Enclosure border remembered per camera (v0.1.6): stored "x,y,w,h".
    // Cameras don't move, so one border per camera serves every capture;
    // drawing it once on any example pre-fills it for the rest.
    fun borderFor(cameraId: String): YoloBox? {
        val raw = prefs.getString("border_$cameraId", null) ?: return null
        val p = raw.split(",").mapNotNull { it.toFloatOrNull() }
        if (p.size != 4) return null
        val b = YoloBox(p[0], p[1], p[2], p[3])
        return if (b.isValid()) b else null
    }

    fun setBorderFor(cameraId: String, border: YoloBox?) {
        val key = "border_$cameraId"
        if (border == null) prefs.edit().remove(key).apply()
        else prefs.edit().putString(key, "${border.x},${border.y},${border.w},${border.h}").apply()
    }

    fun tapoRtspUrl(): String? {
        if (tapoIp.isEmpty() || tapoUser.isEmpty()) return null
        return "rtsp://${tapoUser}:${tapoPass}@${tapoIp}:554/stream1"
    }

    fun haConfigured(): Boolean = haBaseUrl.isNotEmpty() && haToken.isNotEmpty()
    fun mqttConfigured(): Boolean = mqttHost.isNotEmpty()

    companion object {
        /**
         * Forgiving HA address entry: people paste "192.168.1.10:8123",
         * "homeassistant.local:8123/", or even ".../api". Normalise to a
         * bare base URL with a scheme and no trailing slash / /api.
         */
        fun normalizeHaUrl(raw: String): String {
            var u = raw.trim().trimEnd('/')
            if (u.isEmpty()) return u
            if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://$u"
            if (u.endsWith("/api")) u = u.dropLast(4).trimEnd('/')
            return u
        }
    }
}
