package com.animaldetector.learning

/**
 * Label vocabulary — fixed by docs/LEARNING_CONTRACT.md.
 * Behaviour tags are METADATA, never model classes. Only confirmed_label
 * trains the model: bearded_dragon -> YOLO class 0, no_dragon -> empty file.
 * Pure Kotlin, JVM-testable.
 */
object Labels {
    const val BEARDED_DRAGON = "bearded_dragon"
    const val NO_DRAGON = "no_dragon"

    val CONFIRMED_LABELS = listOf(BEARDED_DRAGON, NO_DRAGON)

    /** Behaviour tags; null (shown as "none") is also allowed by the contract. */
    val BEHAVIOUR_TAGS = listOf(
        "basking", "in_hide", "moving", "eating", "drinking", "digging", "other", "uncertain"
    )

    const val CONFIRMED = "confirmed"
    const val CORRECTED = "corrected"
    const val UNCONFIRMED = "unconfirmed"
    val VERIFICATIONS = listOf(CONFIRMED, CORRECTED, UNCONFIRMED)

    /** YOLO class id for a confirmed label, or null when it maps to an empty label file. */
    fun yoloClassId(confirmedLabel: String): Int? = when (confirmedLabel) {
        BEARDED_DRAGON -> 0
        NO_DRAGON -> null
        else -> throw IllegalArgumentException("unknown confirmed_label: $confirmedLabel")
    }

    /** Only user-confirmed or user-corrected records may ever be synced/exported as verified. */
    fun isVerified(verification: String): Boolean =
        verification == CONFIRMED || verification == CORRECTED

    fun isValidBehaviourTag(tag: String?): Boolean =
        tag == null || tag in BEHAVIOUR_TAGS
}

/** MQTT node slug: lowercase, [^a-z0-9]+ -> "_", trimmed. camera.terrarium -> camera_terrarium. */
fun nodeSlug(cameraEntity: String): String =
    cameraEntity.lowercase().replace(Regex("[^a-z0-9]+"), "_").trim('_')
