# Deskside demo video: voiceover script

Entry OC-SS-1022. Nine scenes, one MP3 each. The picture follows the voice: cut, pace and pauses come from the files, so a new recording needs no re-timing.

## For the person making the ElevenLabs voice

1. Use the text below, or the same text in `voiceover/elevenlabs/scene1.txt` to `scene9.txt`. Keep the `<break>` tags. They are pauses, not words.
2. Keep every sentence and its punctuation. The pictures look for the pauses at commas, dashes and full stops.
3. Make one file per scene and name them exactly `scene1.mp3` to `scene9.mp3`.
4. Put them in `video/public/audio/`, over the placeholder files.
5. Say "PolyU" and "PCPD" letter by letter if the voice stumbles: "Poly-U", "P C P D".

Any calm, clear voice at a normal speed works. Scenes may be longer or shorter than the placeholders.

## What changed from the first script, and why

Each line was checked against the code or a report in the repository.

| Scene | First script | Now | Why |
| --- | --- | --- | --- |
| 2 | "never guessing" | "asking you when it isn't sure" | No AI can promise it never guesses. Asking is what the app does. |
| 2 | "the entire interface switches" | "the interface switches" | Two lines on the Home page stay in English in Chinese mode. |
| 4 | "it never steals your mouse" | "it never takes your mouse without asking" | Some apps need the real mouse, and the app asks first. |
| 4 | "2,834 checks" | "2,834 test checks" | The checks ran in test windows. |
| 5 | "10 out of 10 real runs on Gemini and Muse in under two seconds" | "10 out of 10 real runs each on Gemini and Muse, typically in under two seconds" | 1.8 s and 1.4 s are medians. An earlier Gemini round scored 9 of 10, and the picture says so. |
| 6 | "warning on 158 of 158 simulated scams" | "In message tests, it warned on 158 of 158 simulated scams" | The test used made-up messages, not screenshots. |
| 7 | "every Tier 2 and Tier 2S action requires" | "Tier 2 and Tier 2S actions need" | Your own words to Gemini or Muse go out without a card, so "every" is not true. |
| 7 | "typing passwords" | "typing your account passwords" | The app may use a lecture recording's passcode once, when the school's message gives it. |
| 8 | "from 42 percent to zero across 360 simulated bilingual attacks" | "from 42 percent to zero across 100 attacks, and a larger bilingual set was caught 360 out of 360" | They are two different tests in the technical report. |
| 8 | "crypto-shredding backups" | "encrypted backups, crypto-shredding deletion" | Shredding is how deletion works, not the backup. |
| 9 | "4,157 passing offline tests" | "4,441 passing offline tests" | The whole offline suite on v0.1.1, run on 1 January 2027: 4,441 passed, 5 skipped. |
| 9 | "test the 360-attack playground live in our hosted sandbox" | "try the live browser demo today" | The public page is the GitHub Pages demo. |

## Please check before you submit

- **54.7% on real school mail** (scene 9, on screen only). `docs/HANDOFF_2026-12-29.md` gives this number, but the report behind it is not in the repository. The reports that are there say 64.5% for dates and 45.2% for exact matches. To change it, edit `realMail` in `src/theme.ts`.
- **The demo address** in scene 9 is `gwongy.github.io/Deskside`. Open it in a private window before you submit.

## The script

<!-- script:start -->

### Scene 1: The problem and the idea

File: `public/audio/scene1.mp3`

> Every day in Hong Kong, your deadlines, WhatsApp messages, bills, and scam alerts are scattered across five different apps—and one careless click can cost you. Cloud AI wants all of your private data just to help. We took the opposite path: cloud LLM APIs are blocked right at the code boundary. <break time="0.5s" />
>
> Meet Deskside—a local-first personal desktop AI agent that lives entirely on your own PC. Powered by a 3-billion-parameter model running on your graphics card, nothing leaves your machine without your say-so. All people and messages shown in this demo are simulated.
>
> Deskside runs in five clear stages: read, clean, understand, check, and act. Our core rule is simple: the local AI judges meaning, while plain code checks every fact and locks every rule. Neither does the other's job. Watch it work live.

### Scene 2: Ask, and check the source

File: `public/audio/scene2.mp3`

> Type or speak in English or Cantonese inside one auto-threaded chat. Deskside classifies your request into a strict intent schema, calls the right read-only tools across its node graph, and streams a verified answer over AG-UI—asking you when it isn't sure.
>
> Click any deadline from Outlook, WhatsApp, or Canvas to see the exact verbatim quote it came from. Ask "Why?" in Cantonese or English for deterministic reasons, or inspect exactly what the model saw. Correct a mistake once, and it asks before saving a local lesson or custom skill. And the interface switches between English and Traditional Chinese in one tap.

### Scene 3: Portals, study plan, notes

File: `public/audio/scene3.mp3`

> Need to monitor a custom portal like eStudent? Use Teach Mode: click the pages once while forms stay blocked, and Deskside replays that read-only recipe safely. Drop in your class timetable, and deterministic code—not the LLM—packs study blocks around your classes, spots schedule clashes, and runs read-only reminders.
>
> Ask about your own lecture PDFs or Markdown notes—even two-character Chinese terms—and get exact file and page citations, one hundred percent locally.

### Scene 4: Voice and background computer use

File: `public/audio/scene4.mp3`

> When you want Deskside to act across Windows, hold one key and speak while you keep typing. Local speech-to-text transcribes Cantonese or English on CPU and drops your audio immediately. Deskside drives ordinary Windows apps through UI Automation controls—not screenshots—so it never takes your mouse without asking, with zero focus jumps across 2,834 test checks. Password fields are blacked out in memory before any vision fallback, and tapping Escape twice aborts instantly.

### Scene 5: Other apps, other AIs, friends

File: `public/audio/scene5.mp3`

> It can even work with other apps in the background—completing 10 out of 10 real runs each on Gemini and Muse, typically in under two seconds, sending only the exact words you gave it. You can also bring outside AIs into one local MCP group chat on your PC, or let a friend's AI ask if you're free Friday—while code enforces per-friend rules and blocks private facts without your explicit yes.

### Scene 6: Vault, forms, scam check

File: `public/audio/scene6.mp3`

> Bills, bank statements, and health logs live in a separate SQLCipher and DPAPI encrypted vault—tracking due dates and duplicate charges while masking every card number. Upload a fillable PDF, and the model sees only the field labels—never your HKID, passport, or bank details. After you approve the masked card, plain code fills a new copy and never submits.
>
> Got a suspicious screenshot? Press Control-V for instant in-memory local OCR scam detection—catching disguised .bat files and phishing with zero cloud calls. In message tests, it warned on 158 of 158 simulated scams.

### Scene 7: Asking first

File: `public/audio/scene7.mp3`

> Once an agent combines untrusted text, private data, and external actions, prompts alone fail. That's why Tier 2 and Tier 2S actions need an HMAC-signed, single-use approval card showing exactly what stays and what leaves—backed by anti-click-fatigue, an outbound guard with planted leak decoys, and 7-day Undo. Press Cancel, and nothing goes out. And Tier 3—paying, typing your account passwords, or final submissions—has no executor in the codebase at all. Deskside opens the page and stops right in front of the button.

### Scene 8: Under the hood

File: `public/audio/scene8.mp3`

> Under the hood, a deterministic AgentGraph state machine strips hidden text, caps repair to one bounded retry, and writes to a hash-chained audit log. In a live prompt-injection test, malicious instructions are quarantined as data, never orders. In simulated tests, attack success dropped from 42 percent to zero across 100 attacks, and a larger bilingual set was caught 360 out of 360. Every network connection passes a Python socket audit hook, backed by encrypted backups, crypto-shredding deletion, and self-checks mapped to Hong Kong's PDPO and PCPD guidance.

### Scene 9: For Hong Kong

File: `public/audio/scene9.mp3`

> One Tauri desktop app adapts to students, working adults, families, and seniors across Hong Kong—running on an ordinary 8-gigabyte GPU with zero API fees and 4,441 passing offline tests. We're upfront about real-mail limits too, and a 5-to-10 person trial is next. Judges can try the live browser demo today. <break time="0.8s" />
>
> Deskside. Private, useful, and polite enough to ask.

<!-- script:end -->
