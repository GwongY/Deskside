# In-Person User Trial Guide

Use this guide when running the 5–10 person trial on your PC. Each session takes about **10–15 minutes**.

## Before the person arrives

1. Close your own email, browser tabs with personal accounts, and the main Campus Secretary dashboard so nothing personal is visible.
2. Start the isolated trial server in PowerShell from the repository root:
   ```powershell
   .\.venv\Scripts\python.exe scripts/trial.py
   ```
   Confirm the console prints an isolated temporary database path (never `data/secretary.db`).
3. Open a clean browser window to `127.0.0.1:8770`.
4. Confirm you see the **Before we start · 開始前須知** consent page. Do not type anyone's real name anywhere.

## Step 1: Welcome & Consent (2 minutes)

**What to say (English):**
> "Thanks for helping test an inbox helper app I'm building. You'll look at two short made-up inboxes — 20 fake messages each — and answer 5 quick questions for each inbox. You'll do one inbox by hand and the other with the app's help. We're testing the app, not you. Please read the consent notice on screen. We only save a participant number, your group, times, answers, and any comment — no name, no contacts, no voice recording. You must be 18 or older, and you can skip any question or stop at any time."

**What to say (Cantonese / 廣東話):**
> 「多謝你幫手測試我整緊嘅郵箱助手。一陣你會睇兩個虛構郵箱，每個有 20 封假訊息，每個郵箱答 5 條簡單問題。其中一個會人手自己睇，另一個用程式幫手睇。我哋係測試個程式，唔係考你。請你先睇睇畫面上嘅須知：我哋只會記錄編號、類別、時間、答案同自選意見，唔會記姓名、聯絡人或者錄音。參加者要年滿 18 歲，隨時可以跳過問題或者中止。」

**What to do:**
- Let the participant choose their group (`student`, `working`, `family`, or `retired`), tick the **18 or older** box, tick **Agree**, and click **Agree & Start**.
- The app automatically assigns the participant number (`P01`, `P02`, ...) and balances who starts by hand vs. with the app and which inbox (A or B) comes first.

## Step 2: Round 1 and Round 2 (6–10 minutes)

**What to say before Round 1:**
> "Read the messages on the left and pick the best answer on the right. Take your normal pace — don't rush, and don't worry if you want to skip a question. I won't give hints while the timer is running, so the test stays fair."

**What to do:**
- Sit slightly back and stay quiet during both rounds. Do **not** point to the answer or tell them which message is the scam.
- If they ask whether a button is safe to click, say: *"Everything in this test is made-up and offline — nothing sends or opens outside."*
- If they want to stop early, let them click **Stop anytime · 隨時結束** right away.

## Step 3: Short Wrap-Up Survey (2 minutes)

**What to say:**
> "That's both inboxes done! Please fill in these 5 quick questions — how easy each way felt from 1 to 7, whether you'd use it, what you'd pay per month (HK$0 is completely fine), and one optional comment. Honest answers help the most, especially if something felt confusing."

**What to do:**
- Let them click **Save & Finish · 儲存並完成**.
- Confirm the screen shows `Saved as PXX...` and click **Start next person** before the next participant arrives.

## After all sessions (5 to 10 people)

Generate the submission report strictly from `data/trial/results.csv`:

```powershell
.\.venv\Scripts\python.exe eval/trial_report.py
```

This writes `docs/submission/USER_TRIAL.md` labelled `[Real] people, made-up inbox`.
- If fewer than 5 people are recorded, the report will say **too few to compare**.
- Never edit the numbers by hand, and never quote percentages for "users in general".
