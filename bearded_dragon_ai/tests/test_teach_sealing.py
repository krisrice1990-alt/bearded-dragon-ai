"""Teach-to-phone sealing + view copies (teach contract v1).

Pins SPEC §13.11 / §13.2 / §13.14: the sealing known-answer
vectors are FROZEN HEX in this file, generated from the SPEC's
pinned formulas (§10.3) with raw hmac/hashlib — never from the
implementation — and the spec formulas are ALSO re-derived
independently below, so an implementation slip cannot agree
with itself. Tamper and wrong-token opens must release nothing.
View copies: pass-through byte-identical for small frames, the
downscale ladder preserves aspect and fits the caps, EXIF
orientation 2..8 is never published, garbage is a bad_image
skip.

Fixtures use documentation values only.
"""
import hashlib
import hmac
import io
import os
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import teach_phone  # noqa: E402
from teach_phone import (  # noqa: E402
    SkipQuestion, derive_keys, make_view_copy, open_view, seal_view)

TOKEN = "kat-pairing-" + "ab" * 16
WRONG_TOKEN = "kat-pairing-" + "cd" * 16

# Frozen known-answer vectors (SPEC §10.3 pins; generated from
# the spec text with an independent raw-hmac implementation).
KAT_K_ENC = "b9c133c9dc27e976d4c1c49ddf679bc8759d8b5a4098b283e04e708c9944d57a"
KAT_K_MAC = "204c45f1d02c9878ff0e4ce1c0fa2734c4a4991414cce44e6e7685ccc76fe19b"
KAT_NONCE = bytes(range(16))
KAT_PLAINTEXT = b"teach-kat" * 8
KAT_CT = (
    "4be2475b070bad2f0d9e9c748716707dcc87c9356917e35649c90b227d2a"
    "4aa39dc2cdaa93306451c4044327624b2637caf6c0f7a649ff3065fb0ec"
    "9ee4a938e3d05a082a34ec6ad")
KAT_TAG = "0c5f3923a0d8bea809a5b70a3ab0cae3ac365ea4dcb3d5d64dc307a2839d71f9"


def spec_keys(token):
    """HKDF per the spec pins, written from the spec text."""
    ikm = token.encode("utf-8")

    def hkdf(info):
        prk = hmac.new(b"\x00" * 32, ikm, hashlib.sha256).digest()
        block, out, i = b"", b"", 1
        while len(out) < 32:
            block = hmac.new(
                prk, block + info + bytes([i]), hashlib.sha256).digest()
            out += block
            i += 1
        return out[:32]

    return hkdf(b"teach/v1 enc"), hkdf(b"teach/v1 mac")


def spec_seal(token, nonce, data):
    """The whole sealing construction, from the spec text."""
    k_enc, k_mac = spec_keys(token)
    stream, i = b"", 0
    while len(stream) < len(data):
        stream += hmac.new(
            k_enc, nonce + i.to_bytes(8, "big"),
            hashlib.sha256).digest()
        i += 1
    ct = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(
        k_mac, b"teach/v1" + nonce + ct, hashlib.sha256).digest()
    return ct, tag


def jpeg_bytes(size=(800, 600), color=(120, 90, 60), quality=85):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG",
                                       quality=quality)
    return buf.getvalue()


def noisy_jpeg_bytes(size=(1600, 1200)):
    import random
    from PIL import Image
    rng = random.Random(20261027)
    img = Image.frombytes(
        "RGB", size, rng.randbytes(size[0] * size[1] * 3))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def jpeg_with_orientation(size=(800, 600), orientation=6):
    from PIL import Image
    img = Image.new("RGB", size, (100, 110, 120))
    exif = Image.Exif()
    exif[0x0112] = orientation
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, exif=exif)
    return buf.getvalue()


class TestSealingKAT(unittest.TestCase):
    def test_derive_keys_matches_frozen_vector(self):
        k_enc, k_mac = derive_keys(TOKEN)
        self.assertEqual(k_enc.hex(), KAT_K_ENC)
        self.assertEqual(k_mac.hex(), KAT_K_MAC)

    def test_derive_keys_matches_spec_rederivation(self):
        self.assertEqual(derive_keys(TOKEN), spec_keys(TOKEN))
        self.assertEqual(derive_keys(WRONG_TOKEN), spec_keys(WRONG_TOKEN))

    def test_seal_matches_frozen_vector(self):
        sealed = seal_view(TOKEN, KAT_PLAINTEXT, nonce=KAT_NONCE)
        self.assertEqual(sealed["ciphertext"].hex(), KAT_CT)
        self.assertEqual(sealed["tag"].hex(), KAT_TAG)

    def test_seal_matches_spec_rederivation(self):
        data = bytes(range(256)) * 3  # crosses many keystream blocks
        sealed = seal_view(TOKEN, data, nonce=b"\x07" * 16)
        ct, tag = spec_seal(TOKEN, b"\x07" * 16, data)
        self.assertEqual(sealed["ciphertext"], ct)
        self.assertEqual(sealed["tag"], tag)

    def test_round_trip_and_length(self):
        data = jpeg_bytes()
        sealed = seal_view(TOKEN, data)
        self.assertEqual(len(sealed["ciphertext"]), len(data))
        opened = open_view(TOKEN, sealed["nonce"],
                           sealed["ciphertext"], sealed["tag"])
        self.assertEqual(opened, data)

    def test_fresh_nonce_each_seal(self):
        data = b"same frame"
        one = seal_view(TOKEN, data)
        two = seal_view(TOKEN, data)
        self.assertNotEqual(one["nonce"], two["nonce"])
        self.assertNotEqual(one["ciphertext"], two["ciphertext"])

    def test_tamper_releases_nothing(self):
        sealed = seal_view(TOKEN, b"a picture", nonce=b"\x01" * 16)
        ct = bytearray(sealed["ciphertext"])
        ct[0] ^= 0x01
        self.assertIsNone(open_view(
            TOKEN, sealed["nonce"], bytes(ct), sealed["tag"]))
        tag = bytearray(sealed["tag"])
        tag[-1] ^= 0x80
        self.assertIsNone(open_view(
            TOKEN, sealed["nonce"], sealed["ciphertext"], bytes(tag)))
        nonce = bytearray(sealed["nonce"])
        nonce[0] ^= 0x01
        self.assertIsNone(open_view(
            TOKEN, bytes(nonce), sealed["ciphertext"], sealed["tag"]))

    def test_wrong_token_releases_nothing(self):
        sealed = seal_view(TOKEN, b"a picture")
        self.assertIsNone(open_view(
            WRONG_TOKEN, sealed["nonce"],
            sealed["ciphertext"], sealed["tag"]))


class TestViewCopy(unittest.TestCase):
    def test_small_frame_passes_through_byte_identical(self):
        data = jpeg_bytes((800, 600))
        self.assertLessEqual(len(data), teach_phone.VIEW_TARGET_BYTES)
        view, view_size, frame_size = make_view_copy(data)
        self.assertEqual(view, data)
        self.assertEqual(view_size, (800, 600))
        self.assertEqual(frame_size, (800, 600))

    def test_large_frame_downscales_aspect_preserved(self):
        data = noisy_jpeg_bytes((1600, 1200))
        view, view_size, frame_size = make_view_copy(data)
        self.assertEqual(frame_size, (1600, 1200))
        self.assertLessEqual(max(view_size), 960)
        self.assertEqual(view_size, (960, 720))  # 4:3 preserved
        self.assertLessEqual(len(view), teach_phone.VIEW_MAX_BYTES)
        from PIL import Image
        decoded = Image.open(io.BytesIO(view))
        decoded.load()
        self.assertEqual(decoded.size, view_size)

    def test_oversize_is_skipped_not_sent(self):
        data = noisy_jpeg_bytes((1200, 900))
        old_target = teach_phone.VIEW_TARGET_BYTES
        old_max = teach_phone.VIEW_MAX_BYTES
        teach_phone.VIEW_TARGET_BYTES = 32
        teach_phone.VIEW_MAX_BYTES = 64
        try:
            with self.assertRaises(SkipQuestion) as ctx:
                make_view_copy(data)
        finally:
            teach_phone.VIEW_TARGET_BYTES = old_target
            teach_phone.VIEW_MAX_BYTES = old_max
        self.assertEqual(ctx.exception.reason, "oversize")

    def test_garbage_is_bad_image(self):
        with self.assertRaises(SkipQuestion) as ctx:
            make_view_copy(b"this is not a jpeg at all")
        self.assertEqual(ctx.exception.reason, "bad_image")

    def test_orientation_6_never_published(self):
        with self.assertRaises(SkipQuestion) as ctx:
            make_view_copy(jpeg_with_orientation(orientation=6))
        self.assertEqual(ctx.exception.reason, "orientation")

    def test_orientation_3_never_published(self):
        with self.assertRaises(SkipQuestion) as ctx:
            make_view_copy(jpeg_with_orientation(orientation=3))
        self.assertEqual(ctx.exception.reason, "orientation")

    def test_orientation_1_passes_through(self):
        data = jpeg_with_orientation(orientation=1)
        view, _vs, _fs = make_view_copy(data)
        self.assertEqual(view, data)  # still byte-identical

    def test_no_exif_passes_through(self):
        data = jpeg_bytes((640, 480))
        view, _vs, _fs = make_view_copy(data)
        self.assertEqual(view, data)


if __name__ == "__main__":
    unittest.main()
