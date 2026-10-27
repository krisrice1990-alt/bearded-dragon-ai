"""QR encoder (v1.12.59) — vendored pure-Python, byte mode / ECC M.

app/qrencode.py renders the pairing link as a QR code locally
(the payload carries the broker password, so no external QR
service and no new pip dependency are acceptable).

Golden-vector provenance: the two matrices below were produced
by an independent, widely used QR implementation (the
python-qrcode library, MIT-licensed) in byte mode at ECC level
M for the same payloads, and this encoder's output was verified
cell-for-cell identical to that reference for payloads spanning
versions 1-26 during development. The goldens are pinned here
so the encoder can never drift silently: any change to the
data encoding, Reed-Solomon, interleaving, masking, format or
version information that alters the output fails these tests.
"""
import os
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import qrencode  # noqa: E402


def as_rows(matrix):
    return ["".join("1" if cell else "0" for cell in row)
            for row in matrix]


HELLO_WORLD = [
    "111111101100101111111",
    "100000100001001000001",
    "101110100101001011101",
    "101110101001001011101",
    "101110101110101011101",
    "100000101001001000001",
    "111111101010101111111",
    "000000001001100000000",
    "100010111111011111001",
    "000100001011100001111",
    "001111110011011010010",
    "111110001100010000000",
    "111110101010101100110",
    "000000001010111101011",
    "111111101110101011010",
    "100000100101110110011",
    "101110101101011000110",
    "101110100100100011011",
    "101110100111000111000",
    "100000100001010000000",
    "111111101111111110101",
]

V7_DIGITS = [
    "111111100001110101000001000100111100101111111",
    "100000100010111110000100111101000101001000001",
    "101110101110101001101101000011111101001011101",
    "101110101001011100111010110100100101101011101",
    "101110101001010101001111100000110011101011101",
    "100000101100110111001000110111010000001000001",
    "111111101010101010101010101010101010101111111",
    "000000001111011000011000101011111110100000000",
    "101111100000101011011111110101100101001111100",
    "101000001101101000110001100100100100100100111",
    "010110100010000110010000111111010011111001100",
    "001011001010001110100101100101111110010010100",
    "110100100001110100110010100010000001010101000",
    "100101010101101101000011000110111100100110111",
    "111000100011111110011110111011000010111000000",
    "001010011010011101100010100011111100010010101",
    "100111111100101000100101110100100101001101000",
    "110011001100110101001001000000101100100000111",
    "010111111010100100111100111111000011011001000",
    "011111010010110010100101011011111101110010110",
    "101111111000011110111111101101100001111111000",
    "111010001010110011011000111100100101100010111",
    "111010101111011100111010100111010010101011100",
    "110010001010111011101000100011111110100010100",
    "011011111100000100111111100100000001111111000",
    "100011010011101011110010100010111100111100111",
    "100110100100101001000001011001000011000100000",
    "101100000100101011111000100101111101111000101",
    "101011110101000000100100010101000100110011011",
    "110011001011011100101010100000101100110100111",
    "010111101100110000010000111111000011000011000",
    "010011011001100101011111000011111101111100110",
    "110101101000010110011100001101100000010011000",
    "011011011011100101010011000100110101001101111",
    "000010101111011100001101011111000010000000100",
    "011110000111111101111000100011111101111000100",
    "100110100110000011001111110100000110111111000",
    "000000001000101101111000100010111100100010111",
    "111111100011000000111010110001000011101010000",
    "100000101100111100001000100011111101100010110",
    "101110101100001010001111110101000100111111001",
    "101110101100111000101101000110101101010010101",
    "101110101111101101110000111001000010111101010",
    "100000100100000110011001000010011100100100100",
    "111111101011010100000000101100100000011001010",
]


class TestGoldenVectors(unittest.TestCase):
    def test_hello_world_version_1(self):
        matrix = qrencode.encode_matrix("HELLO WORLD")
        self.assertEqual(len(matrix), 21)
        self.assertEqual(as_rows(matrix), HELLO_WORLD)

    def test_digits_version_7(self):
        # 110 bytes -> version 7: the smallest version carrying
        # version information, and a multi-pattern alignment
        # layout, so this golden pins both.
        matrix = qrencode.encode_matrix("0123456789" * 11)
        self.assertEqual(len(matrix), 45)
        self.assertEqual(as_rows(matrix), V7_DIGITS)


class TestStructure(unittest.TestCase):
    def test_finder_patterns_present(self):
        matrix = qrencode.encode_matrix("HELLO WORLD")
        for (r, c) in [(0, 0), (0, 6), (6, 0), (6, 6), (3, 3),
                       (0, 14), (0, 20), (6, 20),
                       (14, 0), (20, 0), (20, 6)]:
            self.assertTrue(matrix[r][c], f"finder module {r},{c}")
        self.assertFalse(matrix[1][1])
        self.assertTrue(matrix[3][3])

    def test_dark_module_set(self):
        matrix = qrencode.encode_matrix("HELLO WORLD")
        self.assertTrue(matrix[len(matrix) - 8][8])

    def test_deterministic(self):
        self.assertEqual(qrencode.encode_matrix("repeat me"),
                         qrencode.encode_matrix("repeat me"))

    def test_size_grows_with_payload(self):
        self.assertEqual(len(qrencode.encode_matrix("a")), 21)
        self.assertGreater(
            len(qrencode.encode_matrix("a" * 100)), 21)


class TestVersionChoice(unittest.TestCase):
    def test_capacity_boundaries(self):
        self.assertEqual(qrencode.choose_version(b"x" * 14), 1)
        self.assertEqual(qrencode.choose_version(b"x" * 15), 2)
        self.assertEqual(qrencode.choose_version(b"x" * 1050), 26)

    def test_too_large_raises(self):
        with self.assertRaises(ValueError):
            qrencode.choose_version(b"x" * 1062)
        with self.assertRaises(ValueError):
            qrencode.encode_matrix("x" * 2000)


class TestSvg(unittest.TestCase):
    def test_svg_shape_and_dark_count(self):
        text = "HELLO WORLD"
        matrix = qrencode.encode_matrix(text)
        svg = qrencode.encode_svg(text)
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.endswith("</svg>"))
        dark = sum(1 for row in matrix for cell in row if cell)
        self.assertEqual(svg.count('fill="#000000"'), dark)

    def test_svg_scale_and_border(self):
        svg = qrencode.encode_svg("HELLO WORLD", scale=2, border=2)
        self.assertIn('width="50"', svg)   # (21 + 2*2) * 2
        self.assertIn('viewBox="0 0 50 50"', svg)


if __name__ == "__main__":
    unittest.main()
