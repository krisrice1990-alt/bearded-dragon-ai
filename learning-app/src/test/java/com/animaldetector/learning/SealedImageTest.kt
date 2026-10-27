package com.animaldetector.learning

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Sealed-picture known-answer tests (SPEC §10.3 + §13.11 duty).
 * Every expected byte here is computed IN THE TEST straight from
 * the pinned formulas with raw javax.crypto Mac — never by calling
 * SealedImage — so an implementation slip can't agree with itself.
 * The pinned formulas: HKDF-HMAC-SHA256, salt = 32 zero bytes, IKM
 * = token string UTF-8, info "teach/v1 enc"/"teach/v1 mac", L=32;
 * keystream block i = HMAC(K_enc, nonce ‖ i), i an 8-byte big-endian
 * counter from 0; tag = HMAC(K_mac, "teach/v1" ‖ nonce ‖ ciphertext).
 */
class SealedImageTest {

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(data)
    }

    /** Test-side HKDF (RFC 5869): extract with the zero salt, expand. */
    private fun hkdf(ikm: ByteArray, info: String): ByteArray {
        val prk = hmac(ByteArray(32), ikm)
        return hmac(prk, info.toByteArray(Charsets.US_ASCII) + byteArrayOf(1))
    }

    /** Test-side sealer, written directly from the pinned spec text. */
    private fun seal(token: String, nonce: ByteArray, plaintext: ByteArray): Pair<ByteArray, ByteArray> {
        val ikm = token.toByteArray(Charsets.UTF_8)
        val kEnc = hkdf(ikm, "teach/v1 enc")
        val kMac = hkdf(ikm, "teach/v1 mac")
        val ct = ByteArray(plaintext.size)
        var offset = 0
        var block = 0L
        while (offset < plaintext.size) {
            val ctr = ByteArray(8)
            var v = block
            for (j in 7 downTo 0) {
                ctr[j] = (v and 0xFF).toByte(); v = v ushr 8
            }
            val ks = hmac(kEnc, nonce + ctr)
            val n = minOf(ks.size, plaintext.size - offset)
            for (k in 0 until n) ct[offset + k] = (plaintext[offset + k].toInt() xor ks[k].toInt()).toByte()
            offset += n
            block++
        }
        val tag = hmac(kMac, "teach/v1".toByteArray(Charsets.US_ASCII) + nonce + ct)
        return ct to tag
    }

    private val token = "0123456789abcdef".repeat(4) // 64 lowercase hex chars, as stored
    private val nonce = ByteArray(16) { it.toByte() }
    private val plaintext = ByteArray(200) { (it * 37 + 11).toByte() } // spans 7 keystream blocks

    @Test fun knownAnswerVectorOpens() {
        val (ct, tag) = seal(token, nonce, plaintext)
        // Sealing is length-preserving under the pinned construction.
        assertEquals(plaintext.size, ct.size)
        assertArrayEquals(plaintext, SealedImage.open(token, nonce, tag, ct))
    }

    @Test fun secondVectorDifferentTokenAndNonce() {
        val token2 = "fedcba9876543210".repeat(4)
        val nonce2 = ByteArray(16) { (0xF0 - it).toByte() }
        val pt = "not-really-a-jpeg-but-bytes".toByteArray(Charsets.UTF_8)
        val (ct, tag) = seal(token2, nonce2, pt)
        assertArrayEquals(pt, SealedImage.open(token2, nonce2, tag, ct))
        // …and the first token cannot open the second vector.
        assertNull(SealedImage.open(token, nonce2, tag, ct))
    }

    @Test fun vectorCarriedThroughMetaInPinnedBase64() {
        // The meta carries nonce/tag as RFC 4648 §5 URL-safe, NO padding.
        val (ct, tag) = seal(token, nonce, plaintext)
        val enc = Base64.getUrlEncoder().withoutPadding()
        val metaJson = "{\"type\":\"teach_question\",\"version\":1," +
            "\"question_id\":\"uncertain_20261027-081500_0.31\"," +
            "\"captured_at\":\"2026-10-27T08:15:00\",\"confidence\":0.31," +
            "\"enc\":{\"alg\":\"hmac-sha256-ctr+etm/v1\"," +
            "\"nonce\":\"${enc.encodeToString(nonce)}\",\"tag\":\"${enc.encodeToString(tag)}\"}," +
            "\"view\":{\"width\":960,\"height\":540,\"bytes\":${ct.size}}," +
            "\"frame\":{\"width\":1280,\"height\":720}}"
        val meta = TeachContract.parseMeta(metaJson, "uncertain_20261027-081500_0.31")
        assertEquals(true, meta != null)
        assertArrayEquals(nonce, meta!!.nonce)
        assertArrayEquals(tag, meta.tag)
        assertArrayEquals(plaintext, SealedImage.open(token, meta.nonce, meta.tag, ct))
    }

    @Test fun singleBitFlipsAreRejected() {
        val (ct, tag) = seal(token, nonce, plaintext)
        val badCt = ct.copyOf()
        badCt[10] = (badCt[10].toInt() xor 0x01).toByte()
        assertNull(SealedImage.open(token, nonce, tag, badCt))
        val badNonce = nonce.copyOf()
        badNonce[3] = (badNonce[3].toInt() xor 0x80).toByte()
        assertNull(SealedImage.open(token, badNonce, tag, ct))
        val badTag = tag.copyOf()
        badTag[31] = (badTag[31].toInt() xor 0x01).toByte()
        assertNull(SealedImage.open(token, nonce, badTag, ct))
    }

    @Test fun wrongTokenIsRejected() {
        val (ct, tag) = seal(token, nonce, plaintext)
        assertNull(SealedImage.open("aaaaaaaaaaaaaaaa".repeat(4), nonce, tag, ct))
        // The rotated-out pairing opens nothing sealed under the new token.
        val (ct2, tag2) = seal("bbbbbbbbbbbbbbbb".repeat(4), nonce, plaintext)
        assertNull(SealedImage.open(token, nonce, tag2, ct2))
    }

    @Test fun wrongSizesAreRejected() {
        val (ct, tag) = seal(token, nonce, plaintext)
        assertNull(SealedImage.open(token, nonce, tag.copyOf(16), ct)) // truncated tag
        assertNull(SealedImage.open(token, nonce.copyOf(8), tag, ct))  // short nonce
        assertNull(SealedImage.open(token, nonce, tag, ByteArray(0)))  // empty ciphertext
        assertNull(SealedImage.open(token, nonce, tag, ct.copyOf(ct.size - 1))) // truncated ct
    }
}
