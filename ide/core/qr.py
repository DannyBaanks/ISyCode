"""A QR code from text: byte mode, medium correction, up to version 13 (331 bytes). No dependency."""
from __future__ import annotations

# Per version, correction level M: (codewords for correction per block, [(blocks, data codewords)]).
_BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]),
           5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
           9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]), 11: (30, [(1, 50), (4, 51)]),
           12: (22, [(6, 36), (2, 37)]), 13: (22, [(8, 37), (1, 38)])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58], 13: [6, 34, 62]}

_EXP, _LOG = [0] * 512, [0] * 256
_value = 1
for _power in range(255):
    _EXP[_power], _LOG[_value] = _value, _power
    _value = (_value << 1) ^ (0x11D if _value & 0x80 else 0)
for _power in range(255, 512):
    _EXP[_power] = _EXP[_power - 255]


def _times(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data: list[int], count: int) -> list[int]:
    generator = [1]
    for power in range(count):
        generator = [x ^ y for x, y in zip(generator + [0], [0] + [_times(c, _EXP[power]) for c in generator])]
    rest = data + [0] * count
    for index in range(len(data)):
        factor = rest[index]
        for offset, coefficient in enumerate(generator):
            rest[index + offset] ^= _times(coefficient, factor)
    return rest[len(data):]


def _codewords(raw: bytes, version: int) -> list[int]:
    extra, groups = _BLOCKS[version]
    room = sum(blocks * size for blocks, size in groups)
    bits = "0100" + format(len(raw), "08b" if version < 10 else "016b") + "".join(format(b, "08b") for b in raw)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [(0xEC, 0x11)[i % 2] for i in range(room - len(data))]
    blocks, start = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[start:start + size])
            start += size
    checks = [_correction(block, extra) for block in blocks]
    longest = max(map(len, blocks))
    return ([block[i] for i in range(longest) for block in blocks if i < len(block)]
            + [check[i] for i in range(extra) for check in checks])


def _bch(value: int, generator: int, bits: int) -> int:
    rest = value << bits
    while rest.bit_length() > bits:
        rest ^= generator << (rest.bit_length() - bits - 1)
    return value << bits | rest


_MASKS = (lambda r, c: (r + c) % 2, lambda r, c: r % 2, lambda r, c: c % 3, lambda r, c: (r + c) % 3,
          lambda r, c: (r // 2 + c // 3) % 2, lambda r, c: r * c % 2 + r * c % 3,
          lambda r, c: (r * c % 2 + r * c % 3) % 2, lambda r, c: ((r + c) % 2 + r * c % 3) % 2)


def _penalty(grid: list[list[bool]]) -> int:
    size, score = len(grid), 0
    lines = ["".join("1" if cell else "0" for cell in row) for row in (*grid, *zip(*grid))]
    for line in lines:
        run = 1
        for a, b in zip(line, line[1:] + "x"):
            if a == b:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        for start in range(size - 10):
            score += 40 * (line[start:start + 11] in {"10111010000", "00001011101"})
    for r in range(size - 1):
        for c in range(size - 1):
            score += 3 * (grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1])
    dark = sum(map(sum, grid))
    return score + 10 * (abs(dark * 20 - size * size * 10) // (size * size))


def matrix(text: str) -> list[list[bool]]:
    """Rows of modules, True for dark. The quiet margin is up to whoever draws it."""
    raw = text.encode("utf-8")
    version = next((v for v, (_extra, groups) in _BLOCKS.items()
                    if len(raw) + (2 if v < 10 else 3) <= sum(b * s for b, s in groups)), None)
    if version is None:
        raise ValueError("El texto no cabe en el código QR.")
    size = version * 4 + 17
    grid: list[list[bool | None]] = [[None] * size for _ in range(size)]

    def put(row, column, dark):
        if 0 <= row < size and 0 <= column < size:
            grid[row][column] = bool(dark)

    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                ring = max(abs(r - 3), abs(c - 3))
                put(top + r, left + c, ring <= 3 and ring != 2)
    for r in _ALIGN[version]:
        for c in _ALIGN[version]:
            if grid[r][c] is None:
                for y in range(-2, 3):
                    for x in range(-2, 3):
                        put(r + y, c + x, max(abs(y), abs(x)) != 1)
    for index in range(8, size - 8):
        put(6, index, index % 2 == 0)
        put(index, 6, index % 2 == 0)
    put(size - 8, 8, True)
    if version >= 7:
        word = _bch(version, 0x1F25, 12)
        for index in range(18):
            put(index // 3, size - 11 + index % 3, word >> index & 1)
            put(size - 11 + index % 3, index // 3, word >> index & 1)

    def mark(mask):
        word = _bch(mask, 0x537, 10) ^ 0x5412  # level M is 00
        for index in range(15):
            bit = word >> index & 1
            put(index if index < 6 else index + 1 if index < 8 else size - 15 + index, 8, bit)
            put(8, size - 1 - index if index < 8 else 7 if index == 8 else 14 - index, bit)

    mark(0)
    bits = "".join(format(word, "08b") for word in _codewords(raw, version))
    free = []
    column, up = size - 1, True
    while column > 0:
        column -= column == 6
        for row in (range(size - 1, -1, -1) if up else range(size)):
            free += [(row, c) for c in (column, column - 1) if grid[row][c] is None]
        column, up = column - 2, not up
    best = None
    for number, mask in enumerate(_MASKS):
        mark(number)
        for index, (row, c) in enumerate(free):
            bit = index < len(bits) and bits[index] == "1"
            grid[row][c] = bit != (mask(row, c) == 0)
        score = _penalty(grid)
        if best is None or score < best[0]:
            best = score, [list(map(bool, row)) for row in grid]
    return best[1]
