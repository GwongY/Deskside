# Hold-to-talk

Bosco, 28 Dec 2026: use the PC normally and tell the AI by voice to do something in the background; short spoken replies.

## What the owner sees
1. Hold **Right Ctrl** (or any key, mouse button or up to three keys the owner chose) in any window, speak Cantonese or English, let go.
2. A small box near the bottom of the screen shows the words. Pressing the key again cancels; holding it starts a new sentence.
3. After 1 to 2.5 seconds the words go to the chat. A second request waits until the first is finished.
4. The box shows the answer. Nothing is spoken unless **Also say a short sentence out loud** is ticked (Bosco, 28 Dec: no need).
5. "Stop" / "停" stops the running job at once.

Off by default. Settings, **Talk to the AI**, or by chat ("turn on voice control").

## Rules
- The microphone is open only while the key is held. The key is read with `GetAsyncKeyState`; there is no keyboard hook.
- The key is the owner's choice: **Change** in Settings, then press it, or by chat ("set the talk key to ctrl d"). Only while
  choosing is every key looked at, by Windows' key state and not by the page, so a button on a microphone or mouse counts too.
  Keys that do harm when held (Enter, Delete, Backspace, Esc, Windows, Alt + F4) are refused (`voice/buttons.py`).
- A combination or a function key is claimed with `RegisterHotKey` while voice is on, so the program in front never gets it:
  Ctrl + D would otherwise add a bookmark in a browser and delete the marked file in Explorer. A claimed key may also be tapped
  once to start and once to finish, for buttons that cannot be held. If another program has it already, Settings says so.
- Sound and text stay in memory: never written to a file, logged or audited. The text becomes an ordinary chat message.
- A voice can ask and never approve: signed cards still need the button in the app. The locked app does not listen.
- The box never takes the front window, the mouse or the keyboard. Only fixed sentences are spoken, never an answer.
- `/ws/voice` accepts only the app's own window (Origin check), and hands the words to one window only.

## Parts (`secretary/voice/`)
| File | Job |
|---|---|
| `service.py` | the loop: hold, record, show, hand over, tell; everything from Windows is handed in |
| `llm/ear.py` | the listening model in its own llama-server, processor only, loaded at the first hold, unloaded when idle, closed with the app |
| `windows.py` | key, microphone (winmm), box (Win32), voice (SAPI over ctypes, `zh-HK` and `en-US` voices of Windows) |
| `words.py` | every sentence, English and Cantonese |
| `dashboard/routes/voice.py`, `static/js/17g_voice.js` | settings card, and the line to the chat page |

## Model
`koelony/Qwen3-ASR-0.6B-Cantonese-HK-GGUF` (Apache 2.0, 611 MB), pinned by revision, size and sha256 in `llm/setup_ai.py`.
It is told the names of the owner's apps, websites and friends, which it then spells right.
Listening test, 28 Dec: 38 of 40 clips made with Windows voices [Simulated]; 19 of 20 sentences by the owner, once each, in a
quiet room [Real]; usually 0.3 s on the processor. Noise and other speakers were not tested.

## Not done
Windows only. The box does not show above a game in exclusive full screen; the voice still answers.
