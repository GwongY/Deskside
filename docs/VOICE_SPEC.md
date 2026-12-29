# Talk to the AI: hold-to-talk and quiet computer use

Bosco, 28 Dec 2026: use the PC normally and tell the AI by voice to do something in the background. "do a job no message pop
out", a reply box only when it is needed, no approval cards in computer use, one switch.

## What the owner sees
1. Hold **Right Ctrl** (or any key, mouse button or up to three keys the owner chose) in any window, speak Cantonese or English, let go.
2. A small box near the bottom shows the words for 1 to 2.5 seconds. Pressing the key again cancels.
3. The job runs quietly: nothing goes into the chat and nothing pops up. Where the AI acts, its own small drawn cursor moves.
4. Only when it matters a **bubble** opens and it speaks: a question, a step that needs a yes, a failure, or an answer that was
   asked for. The bubble can be dragged, closed with its X, and typed into.
5. "Stop" / "停" stops the running job at once.

Off by default. Settings, **AI**, **Turn on talking**: the talk key and using the owner's apps; afterwards both go off and on with the one AI switch
(`desktop_control_enabled` follows `voice_enabled`). While it is on, ordinary apps need no allowing one by one; the kinds that are
never allowed (terminals, password managers, installers, settings, money) stay refused.

## What asks and what does not (`agent_loop/auto_yes.py`)
- Runs at once: opening, typing, saving, renaming, moving files, calendar entries and other small steps (undo as before).
- Asks: anything that reaches people, deletes, shares, uploads, books, signs up or agrees, and every button code cannot read.
- Paying, signing in and final submissions stay the owner's step (T3), as before.
- The owner's own mouse is used only after a yes, or with **Use my cursor without asking** (`use_owner_cursor`, off).

## A yes in words (`voice/consent.py`, `voice/service.py`)
- The bubble shows everything the yes covers: who, and the full text. What does not fit gets its card in the app instead.
- An answer comes only from the talk key or from typing in the bubble. Words begun before the question was shown are no answer.
- Code alone decides a yes, and only when the whole answer is made of agreeing words: the model read "open Spotify" and "yes and
  then delete the old one" as a yes in a test on the PC. The local AI, which never sees the text of the step, only tells a no, a
  new request and an unclear answer apart. Unclear is asked once more; closing the bubble or 280 seconds of silence is a no.
- The yes confirms the signed token of that one step (`/api/approvals/confirm`), so changed content must ask again. When the server
  wants a deliberate second look (428), the same step is asked once more.

## Speaking in the chat (`voice/in_chat.py`, `static/js/17h_talk_in_chat.js`)
Bosco, 29 Dec 2026: "allow voice input in chat / call the ai (live mode)". Two buttons beside the message box, on Windows, while the
switch is on. Hold-to-talk stays the quiet way; a call speaks, because that is what a call is.
- **Microphone button:** listens until 1.6 s of quiet (or Done, or the talk key) and writes the words into the message box. They are not
  sent, so a wrong word can be corrected.
- **Call button:** listens until 1 s of quiet, sends the words as a chat message, reads the answer out loud, listens again. The whole
  conversation stands in the chat. It ends with End call, "bye" / "拜拜" / "stop", the closed window, the lock, or 75 s without speech.
- **Its own voice:** the microphone is closed while the AI thinks and speaks, and opens 0.35 s after the last word, so it cannot hear
  itself. So talking over it does nothing: **Skip** or the talk key cuts an answer short. No echo filter, no download.
- Read out: up to about 320 characters without formatting and links, then "The rest is in the chat." Money and health are only shown.
- A step that needs a yes: its card stands in the chat and its full text in the bubble; a spoken yes presses that one unchanged card.
  What cannot be shown whole needs a press by hand. Hanging up is a no. An answer to a step is read by the same rules as above.
- The same thread runs hold-to-talk and the chat, so the microphone has one user at a time. A sound level for the pause comes from
  the recording itself (`sound.Listening`), 0.1 s pieces at a time. Nothing is saved or logged.

## The bubble and the cursor (`voice/windows.py`, `voice/cursor.py`, `collectors/pointer.py`)
- When the place the AI works at is in view and the owner is watching (that window is in front, or the PC was not touched for 4 s),
  the bubble opens beside the AI's cursor. Otherwise it opens in the upper middle, or where the owner last dragged it
  (`data/bubble-place.json`).
- In a fast move the cursor's tail and its "AI" tag swing to the side it comes from and swing back softly when it stops (`cursor.Lean`,
  drawn with GDI+). When animations are off in Windows it stands at the place at once.
- The cursor is a picture: clicks go through it, it never takes the front window or the owner's mouse, no step waits for it, and
  windows are read without it. It hides when another window covers the place.

## Rules
- The microphone is open only while the key is held, or while the chat page says Listening (see above). The key is read with `GetAsyncKeyState`; there is no keyboard hook.
- The key is the owner's choice: **Change** in Settings, then press it, or by chat ("set the talk key to ctrl d"). Only while
  choosing is every key looked at, by Windows' key state and not by the page, so a button on a microphone or mouse counts too.
  Keys that do harm when held (Enter, Delete, Backspace, Esc, Windows, Alt + F4) are refused (`voice/buttons.py`).
- A combination or a function key is claimed with `RegisterHotKey` while voice is on, so the program in front never gets it:
  Ctrl + D would otherwise add a bookmark in a browser and delete the marked file in Explorer. A claimed key may also be tapped
  once to start and once to finish, for buttons that cannot be held. If another program has it already, Settings says so.
- Sound and text stay in memory: never written to a file, logged or audited. The words run under the
  same rules as a chat message.
- The locked app does not listen, and takes no typed answer.
- A clip with no speech in it (`voice/sound.py`, measured against its own noise) never reaches the listening model, and text that goes
  round in circles is dropped: that model writes sentences for noise, up to thirty times the same one.
- The box never takes the front window, the mouse or the keyboard. Spoken: fixed sentences and
  short answers. Money, health and the text of a step are only shown.
- `/ws/voice` accepts only the app's own window (Origin check), and hands the words to one window only.

## Parts (`secretary/voice/`)
| File | Job |
|---|---|
| `service.py` | the loop: hold, record, show, hand over, tell; everything from Windows is handed in |
| `llm/ear.py` | the listening model in its own llama-server, processor only, loaded at the first hold, unloaded when idle, closed with the app |
| `windows.py` | key, microphone (winmm), box and bubble (Win32), voice (SAPI over ctypes, `zh-HK` and `en-US` voices of Windows) |
| `words.py` | every sentence, English and Cantonese |
| `dashboard/routes/voice.py`, `static/js/17g_voice.js` | the switch, and the page's quiet jobs |

## Model
`koelony/Qwen3-ASR-0.6B-Cantonese-HK-GGUF` (Apache 2.0, 611 MB), pinned by revision, size and sha256 in `llm/setup_ai.py`.
It is told the names of the owner's apps, websites and friends, which it then spells right.
Listening test, 28 Dec: 38 of 40 clips made with Windows voices [Simulated]; 19 of 20 sentences by the owner, once each, in a
quiet room [Real]; usually 0.3 s on the processor. Noise and other speakers were not tested.

## Not done
Windows only. The box does not show above a game in exclusive full screen; the voice still answers.
