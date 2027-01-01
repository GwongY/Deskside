# Video plan (3 minutes at most)

> The film that was made is in [`video/`](../../video/README.md). It runs about 4:55 and has its own script, [`video/VOICEOVER_SCRIPT.md`](../../video/VOICEOVER_SCRIPT.md). The plan below is the earlier, shorter one.

Aim for 2:50. Everything on screen is made up, and the video says so. Record the real app, not a mock-up. Use only steps that worked in your practice run.

## Before you record
1. Make the made-up data and open the app on it (from the project folder, with your own app closed):
   ```powershell
   .venv\Scripts\python scripts\seed_sim_workstation.py
   $env:DB_PATH="data\sim_workstation.db"; $env:FINANCE_DB_PATH="data\sim_finance.db"; $env:DATA_LABEL="simulated"
   .venv\Scripts\python -m secretary dashboard
   ```
   **Check:** the bottom left says **Simulated data**. If it does not, stop: it is your real data.
2. Settings, AI: **On**, talking on, and try the talk key once.
3. Hide everything private: other tabs, mail, notifications (Windows Do not disturb), the account picture and old chats in Gemini, the taskbar if needed.
4. Open Notepad and the Gemini app. Ask one question first, so the AI is awake.
5. Record at 1920 × 1080 with your voice. Practise each scene twice before recording.

## Scenes

| Time | On screen | You say | Words on the picture |
| --- | --- | --- | --- |
| 0:00–0:15 | Home page, slowly down to Coming up | "My deadlines were spread over mail, course sites and portals. So I built a helper that lives on my own PC." | Deskside. All data here is made up |
| 0:15–0:40 | Press the title of an item: the message it came from opens. Then Schedule with the clash warning | "It reads each message on my PC, finds the date and keeps the sentence it came from. It also sees when two things clash." | Read on this PC |
| 0:40–1:10 | A full-screen document in front. Hold the talk key: "Write a shopping list in Notepad." Keep typing in your document, then show Notepad | "I hold one key and talk. It works in the background while I go on typing. It reads the buttons of the app. It does not watch my screen." | No screenshots sent anywhere |
| 1:10–1:30 | Say or type "Send hi to Gemini". Show the message in the Gemini app | "It can use other apps, even another AI. Only the words I gave it go there." | Works in ordinary Windows apps |
| 1:30–1:55 | In Ask: "send an email to ben@example.com: I will be ten minutes late". The card shows the whole email. Press **Cancel** (first set Email sending to "Save drafts" in Settings, Mail) | "Before it sends something to a person, it shows me everything and waits. I say no, so nothing goes out." | Asks before sending, sharing or deleting |
| 1:55–2:10 | Type "pay my hall fee" | "Paying, passwords and handing in work are always mine. No setting changes that." | Never pays. Never types a password |
| 2:10–2:30 | Settings, Your data and privacy, Privacy: **Test injection attack**, then the line that says what was caught | "This mail hides an order for the AI. The app catches it." | 360 of 360 made-up attacks caught |
| 2:30–2:42 | Friends, the AI group with one question and the answers | "I can also put my own AI and others in one chat. Mine shares nothing private without my yes." | Only if you tried it live; else show the settings page |
| 2:42–2:50 | Home page | "Private, useful, and polite enough to ask. Thank you." | Bosco Leung, OC-SS-1022 |

## If something fails
- Record scene by scene and join them. Do not speed up a wait without writing "sped up" on it.
- If a scene does not work twice in a row, leave it out and give its time to the next one. The scenes on asking first (1:30) and the hidden order (2:10) matter most.
- If a group chat uses stand-ins, write "stand-in AIs" on the picture.
- The "made-up attacks" number is from `TEST_REPORT.md`; change it if a new run gives another.

## Sending the entry (Bosco does this)
- To `aiagent_contest@cyberport.hk`, subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`, before **Sun 3 Jan 2027, 23:59 HKT**.
- Attach: `Deskside_Proposal.pptx`, a copy of the student ID, `RESOURCE_DISCLOSURE.md` if allowed, and the video or a link to it.
- Open a video link once in a private window to see that others can watch it.
