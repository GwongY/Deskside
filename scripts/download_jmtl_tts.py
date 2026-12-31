"""Download jmtl/hk-cantonese-cc0-qwen3-tts Cantonese + English samples and/or GGUF weights locally."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HF = "https" + "://huggingface.co"
MAIN_REPO = "jmtl/hk-cantonese-cc0-qwen3-tts"
GGUF_REPO = "jmtl/hk-cantonese-cc0-qwen3-tts-GGUF"
OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "tts_jmtl"


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.stream("GET", url, timeout=120, follow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        if dest.is_file() and total > 0 and dest.stat().st_size == total:
            print(f"[skip] {dest.name} ({total / (1024*1024):.1f} MB already downloaded)")
            return
        tmp = dest.with_suffix(dest.suffix + ".part")
        done = 0
        last_pct = -10
        with tmp.open("wb") as fh:
            for chunk in r.iter_bytes(chunk_size=1024 * 512):
                fh.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = int(done * 100 / total)
                    if pct >= last_pct + 10:
                        print(f"  {dest.name}: {pct}% ({done / (1024*1024):.1f}/{total / (1024*1024):.1f} MB)", flush=True)
                        last_pct = pct
        tmp.replace(dest)
        print(f"[done] {dest} ({dest.stat().st_size / (1024*1024):.2f} MB)")


def fetch_samples() -> list[Path]:
    """Download only Cantonese and English sample clips."""
    r = httpx.get(f"{HF}/api/models/{MAIN_REPO}", timeout=20, follow_redirects=True)
    r.raise_for_status()
    audio_files = [
        s["rfilename"]
        for s in r.json().get("siblings", [])
        if s.get("rfilename", "").startswith("samples/")
        and s.get("rfilename", "").lower().endswith((".wav", ".mp3", ".flac", ".ogg"))
    ]
    canto = [f for f in audio_files if "c11" in f or "yue" in f or "cantonese" in f][:1]
    eng = [f for f in audio_files if "-en." in f or "_en." in f or "english" in f.lower()][:1]
    picked = canto + eng
    saved: list[Path] = []
    for rel in picked:
        dest = OUT_DIR / "samples" / Path(rel).name
        _download(f"{HF}/{MAIN_REPO}/resolve/main/{rel}", dest)
        saved.append(dest)
    return saved


def fetch_gguf(quant: str = "q4_0") -> None:
    files = [
        ("qwen-tokenizer-12hz-q8_0.gguf", OUT_DIR / "qwen-tokenizer-12hz-q8_0.gguf"),
        (
            f"qwen-talker-hk-cantonese-cc0-v0.0.6-{quant}.gguf",
            OUT_DIR / "talker" / f"qwen-talker-hk-cantonese-cc0-v0.0.6-{quant}.gguf",
        ),
    ]
    for remote, dest in files:
        _download(f"{HF}/{GGUF_REPO}/resolve/main/{remote}", dest)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", action="store_true", help="Download HK Cantonese + English sample clips only")
    ap.add_argument("--gguf", action="store_true", help="Download v0.0.6 GGUF talker + 12Hz tokenizer")
    ap.add_argument("--quant", choices=("q4_0", "q8_0"), default="q4_0")
    args = ap.parse_args()
    if args.samples:
        fetch_samples()
    if args.gguf:
        fetch_gguf(args.quant)
    if not args.samples and not args.gguf:
        fetch_samples()


if __name__ == "__main__":
    main()
