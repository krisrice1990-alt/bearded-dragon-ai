"""Minimal QR encoder (byte mode, error level M) — vendored.

The panel's phone-pairing section shows the pairing payload as a
QR code. There is no QR library in the add-on's requirements and
no new pip dependency is added for one screen; sending the payload
to an external QR web service would hand the broker password to a
stranger's server, which is out of the question. So this module
implements just enough of ISO/IEC 18004 to render that one code:

- byte mode only, ECC level M, versions 1-26 (auto-selected)
- standard Reed-Solomon over GF(256) with polynomial 0x11D
- all 8 masks tried, lowest penalty score wins (the spec's rules)

The block table below is the standard ECC-M table from the spec
(ec codewords per block, then (block count, data codewords per
block) groups). The encoder is covered by unit tests that check
structure (size, finder patterns, format information) and by a
known-payload golden matrix test.

Provenance: this module is original work written for this
project, implementing ISO/IEC 18004 (byte mode, ECC level M)
from the specification's published factual tables — the ECC
block table, alignment-pattern centres and remainder bits are
specification data, not code taken from another implementation.
No third-party QR implementation is vendored or adapted. The
module is released under this repository's MIT licence (see
the LICENSE file at the repository root). Its output was
verified during development against independently produced
reference matrices for payloads spanning versions 1-26, and
tests/test_qrencode.py pins a golden matrix in-tree.

Standard library only. Renders an SVG string; the panel serves it
from a token-gated GET route.
"""
from __future__ import annotations

# (ec_per_block, [(num_blocks, data_per_block), ...]) per version.
_ECC_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]),
    4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]),
    7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
    11: (30, [(1, 50), (4, 51)]), 12: (22, [(6, 36), (2, 37)]),
    13: (22, [(8, 37), (1, 38)]), 14: (24, [(4, 40), (5, 41)]),
    15: (24, [(5, 41), (5, 42)]), 16: (28, [(7, 45), (3, 46)]),
    17: (28, [(10, 46), (1, 47)]), 18: (26, [(9, 43), (4, 44)]),
    19: (26, [(3, 44), (11, 45)]), 20: (26, [(3, 41), (13, 42)]),
    21: (26, [(17, 42)]), 22: (28, [(17, 46)]),
    23: (28, [(4, 47), (14, 48)]), 24: (28, [(6, 45), (14, 46)]),
    25: (28, [(8, 47), (13, 48)]), 26: (28, [(19, 46), (4, 47)]),
}

# Alignment pattern centre coordinates per version (spec table).
_ALIGNMENT = {
    2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
    7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
    11: [6, 30, 54], 12: [6, 32, 58], 13: [6, 34, 62],
    14: [6, 26, 46, 66], 15: [6, 26, 48, 70], 16: [6, 26, 50, 74],
    17: [6, 30, 54, 78], 18: [6, 30, 56, 82], 19: [6, 30, 58, 86],
    20: [6, 34, 62, 90], 21: [6, 28, 50, 72, 94],
    22: [6, 26, 50, 74, 98], 23: [6, 30, 54, 78, 102],
    24: [6, 28, 54, 80, 106], 25: [6, 32, 58, 84, 110],
    26: [6, 30, 58, 86, 114],
}

# Remainder bits per version (spec table).
_REMAINDER = {
    1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0,
    11: 0, 12: 0, 13: 0, 14: 3, 15: 3, 16: 3, 17: 3, 18: 3,
    19: 3, 20: 3, 21: 4, 22: 4, 23: 4, 24: 4, 25: 4, 26: 4,
}


def _data_capacity(version: int) -> int:
    _ec, groups = _ECC_M[version]
    return sum(count * per for count, per in groups)


# -- Galois field ----------------------------------------------------
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree: int) -> list:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= _gf_mul(coef, _EXP[i])
            nxt[j + 1] ^= coef
        poly = nxt
    return poly


def _rs_encode(data: list, degree: int) -> list:
    # _rs_generator returns coefficients in ascending order
    # (constant term first, leading 1 last); the shift-register
    # division below wants the divisor highest-degree first,
    # without the leading coefficient.
    divisor = list(reversed(_rs_generator(degree)[:-1]))
    result = [0] * degree
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i in range(degree):
            result[i] ^= _gf_mul(divisor[i], factor)
    return result


# -- data codewords ----------------------------------------------------
def _data_codewords(payload: bytes, version: int) -> list:
    capacity = _data_capacity(version)
    bits: list = []

    def put(value: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)

    put(0b0100, 4)                                   # byte mode
    put(len(payload), 8 if version <= 9 else 16)     # char count
    for byte in payload:
        put(byte, 8)
    cap_bits = capacity * 8
    put(0, min(4, cap_bits - len(bits)))             # terminator
    while len(bits) % 8:
        bits.append(0)
    pad = (0xEC, 0x11)
    i = 0
    while len(bits) < cap_bits:
        put(pad[i % 2], 8)
        i += 1
    out = []
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return out


def _interleaved(payload: bytes, version: int) -> list:
    ec_len, groups = _ECC_M[version]
    data = _data_codewords(payload, version)
    blocks = []
    pos = 0
    for count, per in groups:
        for _ in range(count):
            block = data[pos:pos + per]
            pos += per
            blocks.append((block, _rs_encode(block, ec_len)))
    out = []
    for i in range(max(len(b[0]) for b in blocks)):
        for block, _ec in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ec_len):
        for _block, ec in blocks:
            out.append(ec[i])
    return out


def choose_version(payload: bytes) -> int:
    for version in range(1, 27):
        count_bits = 8 if version <= 9 else 16
        needed = 4 + count_bits + 8 * len(payload)
        if needed <= _data_capacity(version) * 8:
            return version
    raise ValueError("payload too large for a QR code (version 26 max)")


# -- matrix --------------------------------------------------------------
def _base_matrix(version: int):
    size = 17 + 4 * version
    matrix = [[None] * size for _ in range(size)]

    def set_module(x, y, dark, function=True):
        if 0 <= x < size and 0 <= y < size:
            matrix[y][x] = (bool(dark), function)

    def finder(cx, cy):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if not (0 <= x < size and 0 <= y < size):
                    continue
                dist = max(abs(dx), abs(dy))
                matrix[y][x] = (dist != 2 and dist != 4, True)

    finder(3, 3)
    finder(size - 4, 3)
    finder(3, size - 4)
    # Timing patterns.
    for i in range(size):
        if matrix[6][i] is None:
            matrix[6][i] = (i % 2 == 0, True)
        if matrix[i][6] is None:
            matrix[i][6] = (i % 2 == 0, True)
    # Alignment patterns. Every centre combination gets one
    # EXCEPT the three that would sit on the finder patterns
    # (the corner combinations); patterns centred on the timing
    # lines are real and overwrite them.
    coords = _ALIGNMENT.get(version, [])
    if coords:
        corners = {(coords[0], coords[0]), (coords[-1], coords[0]),
                   (coords[0], coords[-1])}
        for cy in coords:
            for cx in coords:
                if (cx, cy) in corners:
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        dist = max(abs(dx), abs(dy))
                        matrix[cy + dy][cx + dx] = (dist != 1, True)
    # Dark module.
    matrix[size - 8][8] = (True, True)
    # Reserve format information areas.
    for i in range(9):
        if matrix[8][i] is None:
            matrix[8][i] = (False, True)
        if matrix[i][8] is None:
            matrix[i][8] = (False, True)
    for i in range(8):
        if matrix[8][size - 1 - i] is None:
            matrix[8][size - 1 - i] = (False, True)
        if matrix[size - 1 - i][8] is None:
            matrix[size - 1 - i][8] = (False, True)
    # Version information (version >= 7).
    if version >= 7:
        info = _version_info(version)
        for i in range(18):
            bit = bool((info >> i) & 1)
            matrix[i // 3][size - 11 + i % 3] = (bit, True)
            matrix[size - 11 + i % 3][i // 3] = (bit, True)
    return matrix


def _bch_remainder(value: int, value_bits: int, gen: int,
                   gen_degree: int) -> int:
    """Remainder of (value * x^gen_degree) divided by the BCH
    generator polynomial ``gen`` over GF(2) — plain long division,
    no shift tricks."""
    rem = value << gen_degree
    for i in range(value_bits + gen_degree - 1, gen_degree - 1, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - gen_degree)
    return rem & ((1 << gen_degree) - 1)


def _version_info(version: int) -> int:
    rem = _bch_remainder(version, 6, 0x1F25, 12)
    return (version << 12) | rem


def _format_info(mask: int) -> int:
    data = mask  # ECC level M indicator bits are 00
    rem = _bch_remainder(data, 5, 0x537, 10)
    return ((data << 10) | rem) ^ 0x5412


_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)


def _place_data(matrix, codewords, version: int, mask: int):
    size = len(matrix)
    bits = []
    for byte in codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    bits.extend([0] * _REMAINDER[version])
    upward = True
    index = 0
    col = size - 1
    while col >= 1:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (col, col - 1):
                if matrix[row][c] is None:
                    bit = bits[index] if index < len(bits) else 0
                    index += 1
                    if _MASKS[mask](row, c):
                        bit ^= 1
                    matrix[row][c] = (bool(bit), False)
        upward = not upward
        col -= 2
    return matrix


def _place_format(matrix, mask: int) -> None:
    size = len(matrix)
    info = _format_info(mask)
    bits = [bool((info >> i) & 1) for i in range(15)]
    # First copy: around the top-left finder.
    positions = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5),
                 (8, 7), (8, 8), (7, 8), (5, 8), (4, 8), (3, 8),
                 (2, 8), (1, 8), (0, 8)]
    for (x, y), bit in zip(positions, bits):
        matrix[y][x] = (bit, True)
    # Second copy: split along the other two finders — bits 0-7
    # run right-to-left along row 8 beside the top-right finder
    # (bit 0 at the far right), bits 8-14 run down column 8
    # beside the bottom-left finder starting just below the
    # dark module's row (bit 8 at row size-7).
    for i in range(8):
        matrix[8][size - 1 - i] = (bits[i], True)
    for i in range(8, 15):
        matrix[size - 15 + i][8] = (bits[i], True)


def _penalty(matrix) -> int:
    size = len(matrix)
    score = 0
    lines = list(matrix) + [[matrix[r][c] for r in range(size)]
                             for c in range(size)]
    for line in lines:
        run = 1
        for i in range(1, len(line)):
            if line[i][0] == line[i - 1][0]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
        for i in range(len(line) - 6):
            window = [cell[0] for cell in line[i:i + 7]]
            if window == [1, 0, 1, 1, 1, 0, 1]:
                before = [cell[0] for cell in line[max(0, i - 4):i]]
                after = [cell[0] for cell in line[i + 7:i + 11]]
                if (len(before) == 4 and not any(before)) or \
                        (len(after) == 4 and not any(after)):
                    score += 40
    for r in range(size - 1):
        for c in range(size - 1):
            if matrix[r][c][0] == matrix[r][c + 1][0] \
                    == matrix[r + 1][c][0] == matrix[r + 1][c + 1][0]:
                score += 3
    dark = sum(1 for row in matrix for cell in row if cell[0])
    total = size * size
    percent = dark * 100 // total
    lower = (percent // 5) * 5
    upper = lower + 5
    score += min(abs(lower - 50), abs(upper - 50)) // 5 * 10
    return score


def encode_matrix(text: str) -> list:
    """The QR module matrix (True = dark) for ``text``."""
    payload = text.encode("utf-8")
    version = choose_version(payload)
    codewords = _interleaved(payload, version)
    best = None
    best_score = None
    for mask in range(8):
        matrix = _place_data(_base_matrix(version), codewords,
                             version, mask)
        _place_format(matrix, mask)
        score = _penalty(matrix)
        if best_score is None or score < best_score:
            best = matrix
            best_score = score
    return [[cell[0] for cell in row] for row in best]


def encode_svg(text: str, scale: int = 6, border: int = 4) -> str:
    """An SVG rendering of the QR code for ``text`` (dark modules
    on white, with the standard quiet zone)."""
    matrix = encode_matrix(text)
    size = len(matrix)
    dim = (size + 2 * border) * scale
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{dim}" '
        f'height="{dim}" viewBox="0 0 {dim} {dim}">',
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>',
    ]
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                x = (c + border) * scale
                y = (r + border) * scale
                parts.append(
                    f'<rect x="{x}" y="{y}" width="{scale}" '
                    f'height="{scale}" fill="#000000"/>')
    parts.append("</svg>")
    return "".join(parts)
