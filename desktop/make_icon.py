"""Write desktop/app-icon.png (1024x1024), the source for `cargo tauri icon app-icon.png`.

Pure standard library (no Pillow): a dark rounded square with a cyan ring and dot.
    python desktop/make_icon.py
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

SIZE = 1024
BG = (11, 16, 27)
CYAN = (77, 226, 255)


def _pixel(x: int, y: int) -> tuple[int, int, int, int]:
    r = 200  # corner radius
    cx, cy = min(max(x, r), SIZE - 1 - r), min(max(y, r), SIZE - 1 - r)
    if math.hypot(x - cx, y - cy) > r:
        return (0, 0, 0, 0)
    d = math.hypot(x - SIZE / 2, y - SIZE / 2)
    if 300 <= d <= 360 or d <= 120:
        return (*CYAN, 255)
    return (*BG, 255)


def write_png(path: Path) -> None:
    rows = bytearray()
    for y in range(SIZE):
        rows.append(0)  # filter: none
        for x in range(SIZE):
            rows.extend(_pixel(x, y))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
           + chunk(b"IEND", b""))
    path.write_bytes(png)


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "app-icon.png"
    write_png(out)
    print(f"wrote {out}")
