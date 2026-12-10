"""Subset Noto Sans HK (variable) to a WOFF2 the dashboard serves itself (no network fonts).

    .venv/Scripts/python.exe scripts/subset_font.py [--src PATH] [--out PATH] [--hkscs]

Needs the dev extra: fonttools + brotli. Keeps the variable weight axis. Glyph coverage: Basic Latin,
Latin-1, General Punctuation, CJK Symbols and Punctuation, Halfwidth/Fullwidth Forms, and every
character encodable in Big5 (cp950). --hkscs adds the HKSCS extension (big5hkscs), which is about
1 MB bigger than the default.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from fontTools import subset

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = Path(r"C:\Windows\Fonts\NotoSansHK-VF.ttf")
DEFAULT_OUT = ROOT / "secretary" / "dashboard" / "static" / "fonts" / "NotoSansHK.woff2"

RANGES = (
    (0x0020, 0x007E),  # Basic Latin
    (0x00A0, 0x00FF),  # Latin-1 Supplement
    (0x2000, 0x206F),  # General Punctuation
    (0x3000, 0x303F),  # CJK Symbols and Punctuation
    (0xFF00, 0xFFEF),  # Halfwidth and Fullwidth Forms
)


def codec_chars(codec: str) -> set[int]:
    """Every non-ASCII character a double-byte codec can decode."""
    out: set[int] = set()
    for lead in range(0x81, 0xFF):
        for trail in range(0x40, 0xFF):
            try:
                text = bytes((lead, trail)).decode(codec)
            except UnicodeDecodeError:
                continue
            out.update(ord(c) for c in text if ord(c) > 0x7F)
    return out


def unicodes(hkscs: bool) -> list[int]:
    chars = {cp for lo, hi in RANGES for cp in range(lo, hi + 1)}
    chars |= codec_chars("big5hkscs" if hkscs else "cp950")
    return sorted(chars)


def build(src: Path, out: Path, *, hkscs: bool = False) -> int:
    opts = subset.Options()
    opts.flavor = "woff2"
    opts.layout_features = ["*"]
    opts.notdef_outline = True
    opts.name_IDs = ["*"]
    opts.hinting = False
    font = subset.load_font(str(src), opts)
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=unicodes(hkscs))
    sub.subset(font)
    out.parent.mkdir(parents=True, exist_ok=True)
    subset.save_font(font, str(out), opts)
    return out.stat().st_size


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--hkscs", action="store_true", help="also include the HKSCS extension (bigger file)")
    args = ap.parse_args()
    size = build(args.src, args.out, hkscs=args.hkscs)
    print(f"wrote {args.out} ({size / 1_000_000:.2f} MB)")


if __name__ == "__main__":
    main()
