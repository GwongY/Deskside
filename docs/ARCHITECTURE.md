# Campus Secretary Agent — Architecture

## 1. Local-First Privacy Boundary

```mermaid
flowchart TD
    OUT["School Outlook on the web (Agent Chrome, read actions only) or Gmail read-only IMAP"] --> PC
    LMS["Canvas / Blackboard / Moodle / any school portal (Agent Chrome CDP 9333, ReadOnlyPage)"] --> PC

    subgraph PC["Student Local PC (127.0.0.1 Trust Zone)"]
        direction TB
        PREP["Canonical Normalizer & Hidden-Content Stripper"]
        LLM["Local LLM (llama-server 127.0.0.1:8080, nanbeige4.3-3b-q4_k_m)"]
        DB["SQLite + FTS5 + Hash-Chained Audit (data/secretary.db)"]
        PREP --> LLM --> DB
    end

    CLOUD["Cloud LLM APIs (OpenAI / Anthropic / Gemini)"] -. "BLOCKED (PrivacyError + AST CI Gate)" .-x PC
    DB -->|"Owner-Only Alerts / T2 .ics / Draft Text"| DISC["Discord Bot (Owner ID Gate)"]
    PC -->|"T2S: one owner-approved email (signed card, COM)"| OL["Classic Outlook (owner's school account)"]
```

Discord is a cloud service, so it sits outside the trust zone. Forms, ID numbers, notes text and
exports never go through it; the bot answers such requests with "open the desktop app". Personal-detail
values (HKID, passport, bank account and so on) never reach the model: form fill sends it field
labels only, and code copies the values from the vault.

**AI group chat (`AI_ROOM_ENABLED=false` by default):** This app still **never** calls a cloud AI API.
When the owner explicitly enables AI group chat (`127.0.0.1:8771`, `/mcp` only) and opens Tailscale
Funnel by hand (`tailscale funnel --bg 8771`), outside AIs (such as Claude Duet or Meta Muse) holding
a per-AI bearer key may call **in** to read and post messages in their one AI group. Normal local-AI
chat sees only the last 12 group messages and member names; private facts enter only after the owner
approves exact words on a signed T2 card (`Share from my app` or a `Held draft`).

**Checking the boundary (`docs/PRIVACY_PROOF_SPEC.md`).** Three layers make the promise checkable:

1. **Network ledger** (`safety/egress.py`): a Python audit hook sees every `socket.getaddrinfo` and
   `socket.connect` in the process, whatever library opened it. Destinations are classified (loopback,
   Discord, Gmail IMAP, an approved scout host, unexpected). With `EGRESS_ENFORCE` on, unexpected ones
   are refused before any packet leaves. Hourly counts go to `egress_event`.
2. **Outbound guard** (`safety/outbound.py`): the text of every Discord message (only through
   `bot/send.py`), approved email and scout URL is checked for saved personal details, ID/phone/card
   shapes, planted decoy values and prompt canaries.
3. **Privacy report** (`privacy_report.py`): ledger [Real], outbound paths, static checks, and an
   offline self-test [Simulated] with a control connection that must be blocked.

Discord `minimal` mode sends counts only. Approval cards show a "Leaves this device / Stays on this PC"
box built from the same signed arguments that run (`safety/outbound_preview.py`).

---

## 2. Permission Ladder (T0, T1, T2, T2S, T3)

```mermaid
flowchart LR
    T0["T0: Read & Parse (Auto)"] --> T1["T1: Local SQLite Write & Discord Alert (Auto)"]
    T1 --> T2["T2: Staged Action (.ics / draft text / link check, Owner Tap Required)"]
    T2 --> T2S["T2S: One Email via Owner's Outlook (signed exact message, owner-given recipients, daily limit)"]
    T2S -. "No executor; ProposedAction schema rejects T3" .-> T3["T3: Pay / Transfer / Submit Portal / Type a password / Delete (Forbidden)"]
```

Other actions on the ladder (11 Dec 2026):
- **T2:** `fill_form` (a new `_FILLED.pdf`, signed over the file hash, plan and a hash of the values) and
  `forget_data` (delete chosen items, a sender or a contact, signed over the exact ids).
- **T0 reads:** `show_timeline`, `check_message` and `ask_notes`.
- Local deletion of the owner's own stored data is not T3. T3 means irreversible external actions; a
  delete here is a T2 card (or the typed word `DELETE` for a full wipe) and is audited.

T2S exists since 10 Dec 2026 (owner decision). With sending, the agent holds all three
Rule-of-Two properties (untrusted input, private data, external communication), so each email
needs the owner's approval of the exact message, and untrusted text can never choose a recipient:
recipients come only from the owner's own chat message or contacts he saved. The autonomous
AgentGraph cannot propose a send (its `ProposedAction` schema has no such kind); only the chat
executor imports `pipeline/send_mail.py`.

---

## 3. `AgentGraph` Deterministic State Machine

```mermaid
stateDiagram-v2
    [*] --> ingest: "RawDocument (T0)"
    ingest --> triage: "Sanitized + Stealth Stripped"
    triage --> commit: "noise / muted sender"
    triage --> extract: "course_code / keep / attack"
    extract --> verify: "Candidates or Pre-LLM Quarantine"
    verify --> extract: "Bounded Repair (max 1 retry)"
    verify --> scout_propose: "Clean Opportunity (T2)"
    verify --> commit: "Verified / Conflict / Quarantined"
    scout_propose --> commit: "Allowlisted T2 ProposedAction"
    commit --> done: "SQLite Commit + audit_chain (T1)"
    commit --> skipped: "Filtered Reason Recorded"
    done --> [*]
    skipped --> [*]
```

---

## 4. Chat and Signed T2 Approvals

```mermaid
sequenceDiagram
    participant U as Student (workspace / desktop)
    participant R as AG-UI router (POST /api/ag-ui)
    participant M as Local LLM / keyword fallback
    participant S as UnifiedChatService
    participant B as Approval broker (HMAC)
    U->>R: message (EN / TC / Cantonese)
    R->>M: classify into a strict intent schema
    M-->>R: intent (T0/T1 read, T2 staged, T2S email, never T3)
    alt T0/T1
        R->>S: run now, stream the answer card
    else T2 (calendar export, draft, link check)
        R->>S: resolve one exact target id, bind arguments (scout: normalised bound_url)
        R->>B: propose -> signed single-use token over the exact arguments
        B-->>U: approval card
        U->>B: POST /api/approvals/confirm (token)
        B->>S: execute only if signature, expiry and single use hold
        S->>S: scout: re-check bound_url == current link, else refuse
    else T2S (send_email)
        R->>S: prepare: item id, recipients from the owner's raw message / saved contacts only,
        Note over S: template body + owner's own words; refuse if off, paused, suspicious item, over limit
        R->>B: propose -> token over {from, to, cc, subject, body, recipient_sources, mode}
        B-->>U: card with the exact From/To/Cc/Subject/body
        U->>B: confirm (428 if < 3 s after the card or < 30 s after another approval)
        B->>S: execute the server's signed copy; all rules checked again
        S->>S: Outlook COM Send (or Drafts); action + audit_chain (tier T2S)
    end
```

**Discord plain-words path (`bot/natural.py`):** the owner's DMs and @mentions go through the same
`UnifiedChatService`. T0/T1 run at once; T2 shows Approve/Cancel buttons over a signed single-use token;
T2S is redirected to the desktop app; T3 is refused. Replies are `defang`ed (no masked links or pings from
mail titles) and sent with no allowed mentions. The bot does not use the `message_content` intent.

## 5. Deployment Modes

| Mode | Entry | Data | Network |
| --- | --- | --- | --- |
| Local workspace | `python -m secretary dashboard` | real or simulated, `data/` | `127.0.0.1` only (LoopbackGuard) |
| Desktop app | `desktop/` (Tauri v2) starts the same backend | per-user app data folder when installed | `127.0.0.1` only |
| Hosted judge sandbox | `uvicorn sandbox.hosted:app` (Docker / Render) | simulated only, reset from a snapshot | public; refuses real data, secrets and a model; never opens links; rate-limited |
