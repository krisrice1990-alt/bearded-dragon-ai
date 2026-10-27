package com.animaldetector.learning

import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Opens pictures sealed by the add-on under teach/v1 (SPEC.md §10.3).
 *
 * PINNED per SPEC.md §10.3 byte-level pins (2026-10-27) — the values
 * below are the contract, not choices:
 *  - HKDF-HMAC-SHA256 (RFC 5869): salt = 32 zero bytes; IKM = the
 *    pairing token STRING's UTF-8 bytes exactly as stored (the 64
 *    lowercase hex characters, NOT the hex-decoded bytes); info =
 *    ASCII "teach/v1 enc" / "teach/v1 mac"; L = 32 bytes per sub-key.
 *  - Encryption: HMAC-SHA256 counter-mode keystream — block i =
 *    HMAC(K_enc, nonce ‖ i) with i an 8-byte big-endian unsigned
 *    integer, first block i = 0 — XORed with the plaintext. Sealed
 *    length == plaintext length.
 *  - Integrity: encrypt-then-MAC — tag = HMAC-SHA256(K_mac,
 *    "teach/v1" ASCII ‖ nonce ‖ ciphertext), full 32 bytes.
 *  - enc.nonce / enc.tag travel in the meta as RFC 4648 §5 URL-safe
 *    base64, NO padding (decoding lives in TeachContract).
 *
 * The tag is verified BEFORE any decryption; any failure returns
 * null and no plaintext is released — a tampered or wrong-token
 * payload yields no picture at all, never a garbled one. Pure
 * Kotlin/JVM (javax.crypto only), no new library, unit-testable.
 */
object SealedImage {

    const val ALG = "hmac-sha256-ctr+etm/v1"
    const val NONCE_BYTES = 16
    const val TAG_BYTES = 32

    private const val SUBKEY_BYTES = 32
    private const val COUNTER_BYTES = 8 // PINNED: 8-byte big-endian, first block 0
    private val INFO_ENC = "teach/v1 enc".toByteArray(Charsets.US_ASCII)
    private val INFO_MAC = "teach/v1 mac".toByteArray(Charsets.US_ASCII)
    private val TAG_PREFIX = "teach/v1".toByteArray(Charsets.US_ASCII)
    private val HKDF_SALT = ByteArray(32) // PINNED: 32 zero bytes (RFC 5869 default)

    private fun hmacSha256(key: ByteArray, data: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(data)
    }

    /** RFC 5869 HKDF with the pinned salt; general expand (L ≤ 32 needs one block). */
    internal fun hkdf(ikm: ByteArray, info: ByteArray, length: Int = SUBKEY_BYTES): ByteArray {
        require(length in 1..(255 * 32))
        val prk = hmacSha256(HKDF_SALT, ikm) // extract: HMAC(salt, IKM)
        val out = ByteArray(length)
        var t = ByteArray(0)
        var written = 0
        var counter = 1
        while (written < length) {
            t = hmacSha256(prk, t + info + byteArrayOf(counter.toByte()))
            val n = minOf(t.size, length - written)
            System.arraycopy(t, 0, out, written, n)
            written += n
            counter++
        }
        return out
    }

    private fun subKeys(pairingToken: String): Pair<ByteArray, ByteArray> {
        val ikm = pairingToken.toByteArray(Charsets.UTF_8)
        return hkdf(ikm, INFO_ENC) to hkdf(ikm, INFO_MAC)
    }

    /** HMAC-SHA256 counter-mode keystream, truncated to [length]. */
    private fun keystream(kEnc: ByteArray, nonce: ByteArray, length: Int): ByteArray {
        val out = ByteArray(length)
        var offset = 0
        var block = 0L
        while (offset < length) {
            val ctr = ByteArray(COUNTER_BYTES)
            var v = block
            for (j in COUNTER_BYTES - 1 downTo 0) {
                ctr[j] = (v and 0xFF).toByte()
                v = v ushr 8
            }
            val b = hmacSha256(kEnc, nonce + ctr)
            val n = minOf(b.size, length - offset)
            System.arraycopy(b, 0, out, offset, n)
            offset += n
            block++
        }
        return out
    }

    private fun computeTag(kMac: ByteArray, nonce: ByteArray, ciphertext: ByteArray): ByteArray =
        hmacSha256(kMac, TAG_PREFIX + nonce + ciphertext)

    /**
     * Verify [tag] over [ciphertext] under the keys derived from
     * [pairingToken], then decrypt. Returns the plaintext JPEG bytes,
     * or null on ANY failure (wrong sizes, wrong token, tampered
     * nonce/ciphertext/tag). Nothing is returned before the tag
     * checks out.
     */
    fun open(pairingToken: String, nonce: ByteArray, tag: ByteArray, ciphertext: ByteArray): ByteArray? {
        if (nonce.size != NONCE_BYTES || tag.size != TAG_BYTES) return null
        if (ciphertext.isEmpty()) return null
        val (kEnc, kMac) = subKeys(pairingToken)
        val expected = computeTag(kMac, nonce, ciphertext)
        if (!MessageDigest.isEqual(expected, tag)) return null
        val ks = keystream(kEnc, nonce, ciphertext.size)
        return ByteArray(ciphertext.size) { i -> (ciphertext[i].toInt() xor ks[i].toInt()).toByte() }
    }
}
