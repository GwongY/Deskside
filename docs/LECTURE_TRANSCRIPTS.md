# Lecture transcripts from recordings

Spec: `docs/LOYAL_UPGRADES_SPEC.md` C2. Code: `secretary/transcribe.py`. Optional.

Drop a lecture recording (`.m4a`, `.mp3`, `.wav`, `.ogg`, `.flac`, `.aac`, `.webm`, `.mp4`) into your notes folder
and run `secretary transcribe`. It transcribes the recording on this PC and saves `<name>.transcript.md` beside it,
one line per segment with its time, like `[00:12:41] ...`. The next collect indexes it with your other notes, so an
answer that uses it shows where in the lecture it came from.

Nothing is sent anywhere. The model is loaded from a folder on this PC with Hugging Face offline mode on, and the
command never downloads anything. Collect never writes to your notes folder; only this command does, when you run it.

## Licences (checked 19 Dec)

- Whisper large-v3-turbo (OpenAI): MIT, per its Hugging Face card. It covers Chinese, and the CTranslate2 copy below
  lists Cantonese (`yue`).
- faster-whisper 1.2.1 (the runtime): MIT, per PyPI.
- `deepdml/faster-whisper-large-v3-turbo-ct2` (the converted model files): MIT, per its Hugging Face card.

## Set up once (Windows)

```powershell
.venv\Scripts\python -m pip install -e ".[audio]"
hf download deepdml/faster-whisper-large-v3-turbo-ct2 --local-dir C:\AI\models\whisper-large-v3-turbo
```

Add to `.env`: `WHISPER_MODEL_DIR=C:\AI\models\whisper-large-v3-turbo` (and `NOTES_DIR` if it isn't set yet).

## Use

```powershell
.venv\Scripts\python -m secretary transcribe                 # detects the language
.venv\Scripts\python -m secretary transcribe --language yue  # Cantonese
.venv\Scripts\python -m secretary transcribe --force         # redo recordings that already have a transcript
```

A recording that already has a newer transcript is skipped. It runs on the GPU if one is free, otherwise the CPU,
which is much slower. Close the main model in llama-server first if the GPU is short of memory.

## Before saying it works for lectures

Test it on a 5-minute recording that mixes Cantonese and English. Check course codes, dates and times against the
recording: a machine transcript can get those wrong, and the transcript file says so at the top.

No terminal needed: Settings → **Lecture transcripts** → **Transcribe new recordings** runs the same steps and shows the same message.
