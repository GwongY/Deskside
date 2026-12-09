"""Escape literal multimodal placeholder tags in SFT jsonl files.

LLaMA-Factory's mm_plugin treats literal ``<image>``, ``<video>`` and ``<audio>``
strings as media placeholders and crashes when no media is attached. Campus mail
may legitimately contain such text, so this tool rewrites them in every string
field (nested too). Only counts are printed, never record contents.

Usage:
    python training/sanitize_media_tags.py                       # writes *.sanitized.jsonl
    python training/sanitize_media_tags.py --in-place --backup   # rewrites, keeps *.jsonl.bak
    python training/sanitize_media_tags.py --mode strip
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

TAG_RE = re.compile(r"<(/?)(image|video|audio)>", re.IGNORECASE)


def _escape(m: re.Match[str]) -> str:
    # Fullwidth angle brackets keep the text readable but are not a placeholder.
    return f"＜{m.group(1)}{m.group(2)}＞"


def sanitize_text(text: str, mode: str = "escape") -> tuple[str, int]:
    if mode == "strip":
        return TAG_RE.subn("", text)
    return TAG_RE.subn(_escape, text)


def sanitize_value(value: Any, mode: str = "escape") -> tuple[Any, int]:
    if isinstance(value, str):
        return sanitize_text(value, mode)
    if isinstance(value, list):
        total = 0
        out = []
        for v in value:
            nv, n = sanitize_value(v, mode)
            out.append(nv)
            total += n
        return out, total
    if isinstance(value, dict):
        total = 0
        out_d = {}
        for k, v in value.items():
            nv, n = sanitize_value(v, mode)
            out_d[k] = nv
            total += n
        return out_d, total
    return value, 0


def sanitize_file(src: Path, dst: Path, mode: str = "escape") -> tuple[int, int, int]:
    """Return (records, records_changed, tags_replaced)."""
    records = changed = tags = 0
    tmp = dst.with_name(dst.name + ".tmp")
    with src.open(encoding="utf-8") as fin, tmp.open("w", encoding="utf-8", newline="\n") as fout:
        for line in fin:
            if not line.strip():
                continue
            obj = json.loads(line)
            new, n = sanitize_value(obj, mode)
            records += 1
            if n:
                changed += 1
                tags += n
            fout.write(json.dumps(new, ensure_ascii=False) + "\n")
    tmp.replace(dst)
    return records, changed, tags


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", default="training/data_scnet", help="directory holding *.jsonl")
    p.add_argument("--glob", default="*.jsonl")
    p.add_argument("--mode", choices=("escape", "strip"), default="escape")
    p.add_argument("--in-place", action="store_true", help="overwrite the source files")
    p.add_argument("--backup", action="store_true", help="with --in-place, keep a .bak copy first")
    args = p.parse_args(argv)

    data_dir = Path(args.data_dir)
    files = sorted(f for f in data_dir.glob(args.glob) if not f.name.endswith(".sanitized.jsonl"))
    if not files:
        print(f"no files matching {args.glob} in {data_dir}")
        return 1
    grand = [0, 0, 0]
    for f in files:
        if args.in_place:
            if args.backup:
                shutil.copy2(f, f.with_name(f.name + ".bak"))
            dst = f
            src = f  # written via a temp file, then swapped in
        else:
            dst = f.with_name(f.stem + ".sanitized.jsonl")
            src = f
        r, c, t = sanitize_file(src, dst, args.mode)
        grand = [grand[0] + r, grand[1] + c, grand[2] + t]
        print(f"{f.name}: records={r} changed={c} tags={t} -> {dst.name}")
    print(f"total: records={grand[0]} changed={grand[1]} tags={grand[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
