# Campus Secretary Agent — Architecture

## 1. Local-First Privacy Boundary

```mermaid
flowchart TD
    OUT["PolyU Outlook (Gmail Read-Only IMAP + Local Attachments)"] --> PC
    LMS["Blackboard Learn Ultra / Canvas / Moodle (Chrome CDP 9333)"] --> PC

    subgraph PC["Student Local PC (127.0.0.1 Trust Zone)"]
        direction TB
        PREP["Canonical Normalizer & Hidden-Content Stripper"]
        LLM["Local Strata LLM (127.0.0.1:8080, qwen4-35b-a3b-compact)"]
        DB["SQLite + FTS5 + Hash-Chained Audit (data/secretary.db)"]
        PREP --> LLM --> DB
    end

    CLOUD["Cloud LLM APIs (OpenAI / Anthropic / Gemini)"] -. "BLOCKED (PrivacyError + AST CI Gate)" .-x PC
    DB -->|"Owner-Only Alerts / T2 .ics / Draft Text"| DISC["Discord Bot (Owner ID Gate)"]
```

---

## 2. Four-Tier Permission Ladder (T0–T3)

```mermaid
flowchart LR
    T0["T0: Read & Parse (Auto)"] --> T1["T1: Local SQLite Write & Discord Alert (Auto)"]
    T1 --> T2["T2: Staged External Action (.ics / /draft / /scout — Owner Tap Required)"]
    T2 -. "ProposedAction Schema Rejects T3" .-> T3["T3: Send Email / Submit Portal / Delete (Unimplemented & Forbidden)"]
```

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
