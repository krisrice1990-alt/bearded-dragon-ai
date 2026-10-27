package com.animaldetector.learning

import java.util.Base64

/**
 * The pairing payload (DESIGN.md §2) — the app's whole connection.
 * The Home Assistant panel delivers it as a deep link
 * `dragonlearning://pair?d=<base64url JSON>` (button tap on the same
 * phone), as the same payload in a QR code (PC path), or as a copied
 * link the user pastes here. It carries the broker settings, the topic
 * node, a dedicated pairing token and the pet's name. No HA OAuth, no
 * HA token, no typed settings anywhere. Pure Kotlin, JVM-testable.
 */
data class Pairing(
    val haLabel: String,
    val mqttHost: String,
    val mqttPort: Int,
    val mqttTls: Boolean,
    val mqttUsername: String,
    val mqttPassword: String,
    val node: String,
    val pairingToken: String,
    val petName: String
) {
    /** Display name for the pet; blank in the payload ⇒ generic wording. */
    fun petDisplay(): String = petName.ifBlank { "your pet" }

    companion object {
        const val KIND = "dragon_learning_pairing"
        const val SCHEME_PREFIX = "dragonlearning://pair"

        /** Parse a payload JSON object. Null on anything malformed. */
        fun parseJson(json: String): Pairing? {
            if (JsonRead.intField(json, "v") != 2L) return null
            if (JsonRead.strField(json, "kind") != KIND) return null
            // The mqtt block is a nested object; the flat field readers
            // are fine because its keys are unique in the payload.
            val host = JsonRead.strField(json, "host")?.trim().orEmpty()
            val port = JsonRead.intField(json, "port") ?: return null
            val node = JsonRead.strField(json, "node")?.trim().orEmpty()
            val token = JsonRead.strField(json, "pairing_token")?.trim().orEmpty()
            if (host.isEmpty() || node.isEmpty() || token.isEmpty()) return null
            if (port !in 1..65535) return null
            return Pairing(
                haLabel = JsonRead.strField(json, "ha_label") ?: "Home Assistant",
                mqttHost = host,
                mqttPort = port.toInt(),
                mqttTls = JsonRead.boolField(json, "tls") ?: false,
                mqttUsername = JsonRead.strField(json, "username") ?: "",
                mqttPassword = JsonRead.strField(json, "password") ?: "",
                node = node,
                pairingToken = token,
                petName = JsonRead.strField(json, "pet_name") ?: ""
            )
        }

        /** base64url-decode a payload body, then parse it. */
        fun decodeBody(body: String): Pairing? {
            val cleaned = body.trim().trim('"')
            if (cleaned.isEmpty()) return null
            val json = try {
                String(Base64.getUrlDecoder().decode(cleaned), Charsets.UTF_8)
            } catch (e: Exception) {
                return null
            }
            return parseJson(json)
        }

        /**
         * Accept whatever the user/app hands us: the full deep link,
         * the bare base64url body, or (fallback) the raw payload JSON.
         * Null when none of it parses — callers show a plain reason.
         */
        fun fromLink(link: String): Pairing? {
            val s = link.trim()
            if (s.isEmpty()) return null
            if (s.startsWith("{")) return parseJson(s)
            val marker = "?d="
            val idx = s.indexOf(marker)
            if (idx >= 0) {
                var body = s.substring(idx + marker.length)
                val cut = body.indexOfAny(charArrayOf('&', '#', ' ', '\n', '\r', '\t'))
                if (cut >= 0) body = body.substring(0, cut)
                return decodeBody(body)
            }
            // A pasted bare payload body (no scheme) is also fine.
            return decodeBody(s)
        }

        /** Build the deep link for a payload JSON (panel-side shape; used by tests). */
        fun linkForJson(json: String): String =
            SCHEME_PREFIX + "?d=" + Base64.getUrlEncoder().withoutPadding()
                .encodeToString(json.toByteArray(Charsets.UTF_8))
    }
}
