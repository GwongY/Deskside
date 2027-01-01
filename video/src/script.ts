// The voiceover script. {markers} are never spoken: each one is a moment the picture waits for. src/timing.ts finds
// that moment in whatever scene1.mp3 ... scene9.mp3 is in public/audio, so a new voice needs no re-timing.
// [pause n] is a silence. tools/export-script.mjs writes the clean text for the voice artist.
export const SCENES: {id: string; title: string; text: string}[] = [
  {id: 'scene1', title: 'The problem and the idea', text: `
{1}Every day in Hong Kong, your deadlines, {1b}WhatsApp messages, {1c}bills, and {1d}scam alerts are scattered across five different apps{2}—and one careless click can cost you. {3}Cloud AI wants all of your private data just to help. {4}We took the opposite path: cloud LLM APIs are {4b}blocked right at the code boundary. [pause 0.5]
{5}Meet Deskside—a local-first personal desktop AI agent that lives entirely on your own PC. {6}Powered by a 3-billion-parameter model running on your graphics card, nothing leaves your machine without your say-so. {6b}All people and messages shown in this demo are simulated.
{7}Deskside runs in five clear stages: {7a}read, {7b}clean, {7c}understand, {7d}check, {7e}and act. {8}Our core rule is simple: the local AI judges meaning, {8b}while plain code checks every fact and locks every rule. Neither does the other's job. {9}Watch it work live.`},
  {id: 'scene2', title: 'Ask, and check the source', text: `
{1}Type or speak in English or Cantonese inside one auto-threaded chat. {2}Deskside classifies your request into a strict intent schema, {2b}calls the right read-only tools across its node graph, {3}and streams a verified answer over AG-UI—asking you when it isn't sure.
{4}Click any deadline from Outlook, WhatsApp, or Canvas to see the exact {4b}verbatim quote it came from. {5}Ask "Why?" in Cantonese or English for deterministic reasons, {5b}or inspect exactly what the model saw. {6}Correct a mistake once, and it asks before saving a local lesson or custom skill. {7}And the interface switches between English and Traditional Chinese in one tap.{8}`},
  {id: 'scene3', title: 'Portals, study plan, notes', text: `
{1}Need to monitor a custom portal like eStudent? Use Teach Mode: {1b}click the pages once {2}while forms stay blocked, {2b}and Deskside replays that read-only recipe safely. {3}Drop in your class timetable, and deterministic code—not the LLM—packs study blocks around your classes, {4}spots schedule clashes, and runs read-only reminders.
{5}Ask about your own lecture PDFs or Markdown notes—{6}even two-character Chinese terms—{6b}and get exact file and page citations, one hundred percent locally.{7}`},
  {id: 'scene4', title: 'Voice and background computer use', text: `
{1}When you want Deskside to act across Windows, hold one key and speak while you keep typing. {2}Local speech-to-text transcribes Cantonese or English on CPU and drops your audio immediately. {3}Deskside drives ordinary Windows apps through UI Automation controls—not screenshots—{4}so it never takes your mouse without asking, {4b}with zero focus jumps across 2,834 test checks. {5}Password fields are blacked out in memory before any vision fallback, {6}and tapping Escape twice aborts instantly.{7}`},
  {id: 'scene5', title: 'Other apps, other AIs, friends', text: `
{1}It can even work with other apps in the background—{2}completing 10 out of 10 real runs each on Gemini and Muse, {3}typically in under two seconds, {3b}sending only the exact words you gave it. {4}You can also bring outside AIs into one local MCP group chat on your PC, {6}or let a friend's AI ask if you're free Friday—{6b}while code enforces per-friend rules {5}and blocks private facts without your explicit yes.{7}`},
  {id: 'scene6', title: 'Vault, forms, scam check', text: `
{1}Bills, bank statements, and health logs live in a separate SQLCipher and DPAPI encrypted vault—{2}tracking due dates and duplicate charges while masking every card number. {3}Upload a fillable PDF, {4}and the model sees only the field labels—never your HKID, passport, or bank details. {5}After you approve the masked card, plain code fills a new copy and never submits.
{6}Got a suspicious screenshot? Press Control-V for instant in-memory local OCR scam detection—{7}catching disguised .bat files and phishing with zero cloud calls. {7b}In message tests, it warned on 158 of 158 simulated scams.{8}`},
  {id: 'scene7', title: 'Asking first', text: `
{1}Once an agent combines untrusted text, private data, and external actions, prompts alone fail. {1b}That's why Tier 2 and Tier 2S actions need an HMAC-signed, single-use approval card {2}showing exactly what stays and what leaves—{2b}backed by anti-click-fatigue, {3}an outbound guard with planted leak decoys, and 7-day Undo. {3b}Press Cancel, and nothing goes out. {4}And Tier 3—paying, typing your account passwords, or final submissions—{5}has no executor in the codebase at all. {5b}Deskside opens the page and stops right in front of the button.{6}`},
  {id: 'scene8', title: 'Under the hood', text: `
{1}Under the hood, a deterministic AgentGraph state machine strips hidden text, {1b}caps repair to one bounded retry, {2}and writes to a hash-chained audit log. {3}In a live prompt-injection test, malicious instructions are quarantined as data, never orders. {4}In simulated tests, attack success dropped from 42 percent to zero across 100 attacks, {4b}and a larger bilingual set was caught 360 out of 360. {5}Every network connection passes a Python socket audit hook, {5b}backed by encrypted backups, crypto-shredding deletion, {5c}and self-checks mapped to Hong Kong's PDPO and PCPD guidance.{6}`},
  {id: 'scene9', title: 'For Hong Kong', text: `
{1}One Tauri desktop app adapts to {1a}students, {1b}working adults, {1c}families, {1d}and seniors across Hong Kong—{1e}running on an ordinary 8-gigabyte GPU with zero API fees and 4,441 passing offline tests. {2}We're upfront about real-mail limits too, and a 5-to-10 person trial is next. {2b}Judges can try the live browser demo today. [pause 0.8]
{3}Deskside. {3b}Private, useful, and polite enough to ask.{4}`},
];

/** What is said, without markers. ElevenLabs reads the break tags; other voices get a full stop's pause. */
export const spoken = (text: string, breaks = false) =>
  text.replace(/\{[^}]*\}/g, '').replace(/\[pause ([\d.]+)\]/g, (_, s) => (breaks ? `<break time="${s}s" />` : ''))
    .replace(/[ \t]+\n/g, '\n').trim();
