"""Free placeholder voiceover with edge-tts, one MP3 per scene, from src/script.ts.

    pip install edge-tts && node --no-warnings tools/export-script.mjs && python tools/placeholder_voice.py

Replace public/audio/scene1.mp3 ... scene9.mp3 with the ElevenLabs files later; nothing else has to change.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

import edge_tts

HERE = Path(__file__).resolve().parents[1]
VOICE = "en-US-AndrewNeural"


async def one(f: Path, out: Path, truth: dict) -> None:
    proxy = os.environ.get("HTTPS_PROXY") or None
    for attempt in range(4):
        try:
            com = edge_tts.Communicate(f.read_text(encoding="utf-8"), VOICE, rate="+6%", boundary="WordBoundary", proxy=proxy)
            audio, words = bytearray(), []
            async for c in com.stream():
                if c["type"] == "audio":
                    audio += c["data"]
                elif c["type"] == "WordBoundary":
                    words.append([c["text"], c["offset"] / 1e7, c["duration"] / 1e7])
            (out / f"{f.stem}.mp3").write_bytes(audio)
            truth[f.stem] = words
            return
        except Exception as e:  # noqa: BLE001
            print(f.stem, type(e).__name__, e, file=sys.stderr)
            await asyncio.sleep(2 * (attempt + 1))
    raise SystemExit(f"no voice for {f.stem}")


async def main() -> None:
    out, truth = HERE / "public" / "audio", {}
    out.mkdir(parents=True, exist_ok=True)
    await asyncio.gather(*(one(f, out, truth) for f in sorted((HERE / "voiceover").glob("scene*.txt"))))
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(truth), encoding="utf-8")


asyncio.run(main())
