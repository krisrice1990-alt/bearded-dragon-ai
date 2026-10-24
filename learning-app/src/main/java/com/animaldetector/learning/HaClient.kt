package com.animaldetector.learning

import java.net.ConnectException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException
import javax.net.ssl.SSLException

/** An error whose message is written for the user, not for a log file. */
class HaException(message: String) : Exception(message)

/**
 * Tiny Home Assistant REST client (HttpURLConnection, no third-party deps).
 * Uses a user-supplied long-lived access token from Settings.
 * The token is only ever sent to the user's own HA base URL; never logged.
 * All calls are blocking — call from a background thread.
 *
 * v0.1.1: failures are NEVER silent. Every fetch path throws HaException
 * with a plain-language reason the screens show verbatim (the v0.1.0 bug
 * report was a blank live view with no usable explanation).
 */
class HaClient(private val settings: SettingsStore) {

    data class Presence(val present: Boolean, val confidence: Float?)

    private fun plainTransportError(e: Exception): HaException = when (e) {
        is HaException -> e
        is UnknownHostException ->
            HaException("Can't find the Home Assistant address '${settings.haBaseUrl}'. " +
                "Check the address in Settings (for home use it looks like http://192.168.x.x:8123).")
        is ConnectException, is SocketTimeoutException ->
            HaException("Can't reach Home Assistant at ${settings.haBaseUrl}. " +
                "Is this phone on your home Wi-Fi? If you're away from home, use your " +
                "remote Home Assistant address instead.")
        is SSLException ->
            HaException("The secure connection to Home Assistant failed (certificate problem). " +
                "If your HA uses a self-signed certificate, use your http:// home address on your own Wi-Fi.")
        else ->
            HaException("Connection problem: ${e.message ?: e.javaClass.simpleName}")
    }

    private fun get(path: String): Pair<Int, ByteArray> {
        if (!settings.haConfigured()) {
            throw HaException("Home Assistant isn't set up yet. Open Settings and add your " +
                "Home Assistant address + long-lived token — the camera picture comes from HA.")
        }
        val conn = URL(settings.haBaseUrl + path).openConnection() as HttpURLConnection
        conn.requestMethod = "GET"
        conn.connectTimeout = 8000
        conn.readTimeout = 10000
        conn.instanceFollowRedirects = false
        conn.setRequestProperty("Authorization", "Bearer ${settings.haToken}")
        try {
            val code = conn.responseCode
            val body = (if (code in 200..299) conn.inputStream else conn.errorStream)
                ?.readBytes() ?: ByteArray(0)
            return code to body
        } catch (e: Exception) {
            throw plainTransportError(e)
        } finally {
            conn.disconnect()
        }
    }

    private fun authHint(code: Int): String? = when (code) {
        401, 403 -> "Home Assistant rejected the access token (HTTP $code). " +
            "In Home Assistant: tap your profile (bottom left) → Security → " +
            "Long-lived access tokens → Create token, then paste it into Settings here."
        else -> null
    }

    /** GET /api/ — true when HA answers 200 with the configured token. */
    fun ping(): Boolean {
        if (!settings.haConfigured()) return false
        return try { get("/api/").first == 200 } catch (e: Exception) { false }
    }

    /** GET /api/ — null on success, otherwise the plain-language reason. */
    fun pingError(): String? {
        if (!settings.haConfigured()) {
            return "Home Assistant isn't set up yet (Settings: HA address + token)."
        }
        return try {
            val (code, _) = get("/api/")
            when {
                code == 200 -> null
                authHint(code) != null -> authHint(code)
                code in 300..399 -> "Home Assistant redirected the request (HTTP $code). " +
                    "The address in Settings is probably wrong — " +
                    "use the plain base address, e.g. http://192.168.x.x:8123."
                else -> "Home Assistant answered HTTP $code at ${settings.haBaseUrl}. " +
                    "Check the address in Settings."
            }
        } catch (e: HaException) {
            e.message
        }
    }

    /** One JPEG frame via camera_proxy. Throws HaException (plain language). */
    fun fetchSnapshot(entityId: String): ByteArray {
        val (code, body) = get("/api/camera_proxy/$entityId")
        authHint(code)?.let { throw HaException(it) }
        if (code == 404) {
            throw HaException("Home Assistant answered, but it has no camera called " +
                "'$entityId' (HTTP 404). Check the camera entity id in Settings.")
        }
        if (code != 200) {
            throw HaException("The camera request failed: Home Assistant answered HTTP $code.")
        }
        if (body.size < 100 || !(body[0] == 0xFF.toByte() && body[1] == 0xD8.toByte())) {
            val looksLikeWebPage = body.isNotEmpty() && body[0] == '<'.code.toByte()
            throw HaException(
                if (looksLikeWebPage)
                    "Home Assistant returned a web page instead of a camera picture. " +
                        "The address in Settings is probably wrong or points at a login page."
                else
                    "The camera reply wasn't a picture (${body.size} bytes). " +
                        "The camera may be offline in Home Assistant."
            )
        }
        return body
    }

    /**
     * Full setup check for the Settings screen: HA reachable + token
     * accepted + one real camera frame. Returns a plain-language verdict.
     */
    fun testConnection(): String {
        pingError()?.let { return "✗ $it" }
        return try {
            val frame = fetchSnapshot(settings.cameraEntity)
            "✓ Connected. Home Assistant answered and the camera " +
                "(${settings.cameraEntity}) sent a picture (${frame.size / 1024} KB). Setup looks right."
        } catch (e: HaException) {
            "✗ Home Assistant is reachable, but the camera check failed: ${e.message}"
        }
    }

    fun fetchState(entityId: String): String? {
        val (code, body) = get("/api/states/$entityId")
        if (code != 200) return null
        return body.toString(Charsets.UTF_8)
    }

    /** Presence entity the add-on publishes for camera.terrarium's dragon class. */
    fun presenceEntity(cameraEntity: String): String =
        "binary_sensor.${nodeSlug(cameraEntity)}_bearded_dragon_present"

    /**
     * Last add-on detection for the Label screen's AI-prefill, when reachable.
     * state on -> bearded_dragon, off -> no_dragon; a "confidence" attribute,
     * if the add-on publishes one, is parsed; otherwise null. Null overall
     * when HA is unreachable or the entity does not exist.
     */
    fun fetchPresence(cameraEntity: String): Presence? {
        val json = try { fetchState(presenceEntity(cameraEntity)) } catch (e: Exception) { null }
            ?: return null
        val state = Regex("\"state\"\\s*:\\s*\"(on|off|unavailable|unknown)\"").find(json)
            ?.groupValues?.get(1) ?: return null
        if (state == "unavailable" || state == "unknown") return null
        val conf = Regex("\"confidence\"\\s*:\\s*([0-9.]+)").find(json)
            ?.groupValues?.get(1)?.toFloatOrNull()
        return Presence(present = state == "on", confidence = conf)
    }
}
