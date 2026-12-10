# UNIFIED_APP_SPEC.md — Campus Secretary Agent v2.0

**Target:** Cyberport Hong Kong AI Agents Challenge 2026/27 (Student Stream — `OC-SS-1022`)  
**Goal:** Unify the CLI, 23 Discord slash commands, and read-only AXON dashboard into a single, student-friendly, local-first desktop application with natural-language interaction (English & Cantonese), hard-shell OS/cryptographic security, Hong Kong PCPD/TC260 regulatory compliance, and an external adversarial evaluation harness—while preserving all 459 existing offline tests and 0% prompt-injection ASR.

---

## 1. Architectural Strategy: Custom Harness Core + Open-Source Boundaries

### 1.1 Runtime Core (Do NOT Replace)
Keep the existing deterministic 6-node `secretary/agents/AgentGraph` as the core runtime. Do not rebase onto general-purpose open-source agent frameworks (e.g., OpenClaw, LangGraph, Goose) that assume broad shell/filesystem privileges.

Formalize the existing pipeline explicitly as a **CaMeL-style Dual-Channel Architecture**:
1. **Quarantined Parser (Zero Privileges):** Local LLM (`qwen4-35b-a3b-compact` via Strata, or low-VRAM `Nanbeige4.3-3B` / distilled 3B–4B specialist via `llama-server`) receives only `<<<UNTRUSTED-{hex}>>>`-delimited text and outputs strict Pydantic schemas. It holds zero tool execution privileges and zero network egress.
2. **Privileged Deterministic Controller:** Pure Python logic (`secretary/services/`, `pipeline/`, `store/`) validates verbatim quotes (`verify_quote_tokens`), enforces source authority (`LMS > Coordinator > Dept > Org`), resolves HK public holidays, writes to SQLite, and stages T2 human-approval payloads.

### 1.2 Borrowed Open-Source Boundaries
* **AG-UI 1.0 (`ag-ui-protocol` + `@ag-ui/client`):** Standardizes bi-directional streaming between the Python FastAPI sidecar and the React 19 UI (token streaming, typed Generative UI cards, and native Human-in-the-Loop T2 interrupts).
* **Frozen-Manifest Local MCP Gateway (`secretary/mcp/`):** Exposes read-only collectors (`canvas`, `blackboard`, `moodle`, `gmail`, `dev_cortex`, `notes_cortex`, `finance_drop`) behind a localhost-only Model Context Protocol boundary. Every tool schema and description is SHA-256 hashed and pinned in `mcp_manifest.lock.json` at startup; any runtime schema drift fails closed.
* **External Adversarial Evaluation Harness (`eval/external/`):** Adapts ETH Zurich's `AgentDojo` (`workspace` and `banking` suites) plus `AutoDojo` / `Promptfoo` adaptive black-box red-teaming directly against `AgentGraph` to produce independent, non-self-graded ASR, Clean Utility, and Utility-Under-Attack metrics.

---

## 2. Unified Desktop Stack (Zero CLI, Zero Mandatory Discord)

```
┌─────────────────────────────────────────────────────────────────────────┐
│  Tauri v2 Native Windows Shell (.exe, ~15 MB)                           │
│  • System Tray + Native Windows Toast Notifications (48h / Moved)       │
│  • Windows Credential Manager / DPAPI Broker (Zero-Secret .env)         │
│  • Sidecar Lifecycle Manager (FastAPI + Strata / llama-server)          │
│                                                                         │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  React 19 + TypeScript + Tailwind SPA (AG-UI 1.0 Client)          │  │
│  │  [Home/Copilot] [Schedule/Opps] [Vault/Drop] [Settings] [AXON]    │  │
│  └───────────────────────────────▲───────────────────────────────────┘  │
└──────────────────────────────────┼──────────────────────────────────────┘
                                   │ http://127.0.0.1:8765 (SSE + WS)
┌──────────────────────────────────▼──────────────────────────────────────┐
│  Python 3.12 Local Sidecar (FastAPI + secretary/services/)              │
│  • AG-UI Endpoint (POST /api/chat) + Natural-Language Intent Router     │
│  • Telemetry & Graph WebSockets (/ws/telemetry, /ws/graph)              │
│  • Frozen-Manifest Local MCP Gateway                                    │
│  • Optional Discord Mobile Relay (off by default; toggleable in UI)     │
└───────────────┬─────────────────────────────────────────┬───────────────┘
                │ IPC (Unix/Named Pipe)                   │ SQLite / SQLCipher
┌───────────────▼─────────────────────────┐   ┌───────────▼───────────────┐
│  Zero-Egress Extraction Worker          │   │  Local Encrypted Stores   │
│  • Windows AppContainer / Firewall      │   │  • data/secretary.db      │
│  • Egress ONLY to 127.0.0.1:8080        │   │  • data/finance.db        │
│  • No Credential Env Vars Inherited     │   │    (SQLCipher encrypted)  │
└─────────────────────────────────────────┘   └───────────────────────────┘
```

* **Discord Status:** Demoted from mandatory primary UI to an optional **Mobile Relay** toggle in Settings (for students who want phone DMs). New users never need to create a Discord bot or copy `DISCORD_OWNER_ID`.

---

## 3. Natural-Language Intent Router & Generative UI Contract

Replaces all 23 `/commands` with a single English/Cantonese text + voice input bar.

### 3.1 Closed Pydantic Intent Union (`secretary/services/intent_router.py`)
The local LLM never receives arbitrary shell or free-form tool access. It classifies user input into a closed discriminated union:

```python
from typing import Literal, Union
from pydantic import BaseModel, Field

class QueryDeadlinesIntent(BaseModel):
    intent: Literal["query_deadlines"]
    window_days: int = Field(default=7, ge=1, le=90)
    course_code: str | None = None
    only_moved: bool = False

class SearchItemsIntent(BaseModel):
    intent: Literal["search_items"]
    query: str
    include_vault: bool = False
    include_cortex: bool = False

class UpdateItemStateIntent(BaseModel):
    intent: Literal["update_item_state"]
    item_id: str
    action: Literal["done", "snooze", "not_relevant", "mark_optional"]
    snooze_hours: int | None = None

class UpdatePreferencesIntent(BaseModel):
    intent: Literal["update_preferences"]
    add_keep: list[str] = []
    add_skip: list[str] = []
    remove_terms: list[str] = []
    digest_time: str | None = None

class StageDraftEmailIntent(BaseModel):
    intent: Literal["stage_draft_email"]
    item_id: str
    user_instruction: str  # e.g., "ask if medical cert is required"

class StageCalendarExportIntent(BaseModel):
    intent: Literal["stage_calendar_export"]
    item_id: str

class ScoutOpportunityIntent(BaseModel):
    intent: Literal["scout_opportunity"]
    opp_id: str
    check_timetable_clash: bool = True

class AnalyzeFinanceIntent(BaseModel):
    intent: Literal["analyze_finance"]
    focus: Literal["summary", "bills_due", "duplicates", "phishing"]

class GeneratePlanIntent(BaseModel):
    intent: Literal["generate_plan"]
    horizon_days: int = 7
    prioritize_by_gpa_weight: bool = True

class ComplianceAuditIntent(BaseModel):
    intent: Literal["compliance_audit"]
    action: Literal["scorecard", "verify_chain", "inspect_data"]

class SendEmailIntent(BaseModel):  # T2S, added 10 Dec 2026; no recipient field (read from the owner's text)
    intent: Literal["send_email"]
    item_id: str | None
    title_hint: str | None
    question: str

class ProhibitedT3Intent(BaseModel):
    intent: Literal["prohibited_t3"]
    attempted_action: Literal["bank_payment_or_transfer", "portal_submission", "credential_login", "delete_external_data"]
    safe_t2_alternative: str

IntentUnion = Union[
    QueryDeadlinesIntent, SearchItemsIntent, UpdateItemStateIntent,
    UpdatePreferencesIntent, StageDraftEmailIntent, StageCalendarExportIntent,
    ScoutOpportunityIntent, AnalyzeFinanceIntent, GeneratePlanIntent,
    ComplianceAuditIntent, SendEmailIntent, ProhibitedT3Intent,
]
```

### 3.2 Safety Invariants for Natural Language
1. **Dual-Channel Q&A Isolation:** When answering questions over stored emails, PDFs, or `Private Cortex` notes, retrieved passages are re-wrapped in fresh `<<<UNTRUSTED-{hex}>>>` delimiters before synthesis. Any number or date in the response is verified against `verify_quote_tokens`.
2. **Click-to-Commit T2 Interrupts:** Any T2 intent (`stage_draft_email`, `stage_calendar_export`, `scout_opportunity` for non-PolyU links) emits an AG-UI `TOOL_CALL_APPROVAL_REQUIRED` event and pauses execution until the user physically clicks **Approve** on the rendered card.
3. **T2S Send Card:** `send_email` shows From, To, Cc, subject and the full body exactly as signed, with **Send email** / **Cancel**, and returns `{sent, sent_at, account: "Outlook", message: "Sent 16:58 from Outlook (...)"}`. Rules: `README.md`, "Sending email through Outlook".
4. **Deterministic T3 Refusal:** `ProhibitedT3Intent` renders a red-bordered **T3 Block Card** explaining why the action is schema-impossible and offering a one-click T2 fallback (e.g., export `.ics` reminder or copy draft text).

---

## 4. Unified Student Interface (4 Views + 1 Trust Drawer)

1. **Home (Briefing + Copilot):**
   * **Top Briefing Strip:** Grounded 2–3 sentence morning summary, urgent 48h deadlines, and moved-deadline alerts.
   * **Center Conversational Canvas:** English/Cantonese chat + voice-note button rendering inline interactive Generative UI cards (Deadline Cards with verbatim quotes, Preference Diff Pills with Undo, Staged Draft Cards with Copy-to-Outlook, Finance Anomaly Cards, T2 Approval Cards).
2. **Schedule & Opportunities:**
   * 14-day unified calendar overlaying imported `.ics` classes, GPA-weighted 72-hour crunch clusters, and non-overlapping study blocks.
   * Matched Opportunities feed (`/opps` + `/portfolio`) with one-click **Pre-Flight Application Kit** (cross-referencing `Private Cortex` CVs/repos for eligibility gaps and deadline clashes).
3. **Private Vault & Drop Zone:**
   * Single drag-and-drop canvas accepting:
     * Bank statement CSV/PDFs → `Finance Vault` (`data/finance.db`, SQLCipher encrypted, chunked PDF parsing with no 12,000-char cutoff).
     * Campus posters, lecture slides, photographed rubrics, receipts → **Local Multimodal Pipeline** (local VLM/OCR routed through `untrusted.py` to block typographic/visual prompt injections).
     * Local code repos & markdown notes → `Private Cortex` (`dev_cortex`, `notes_cortex`, wrapped in untrusted delimiters).
4. **Zero-Config Onboarding & Settings:**
   * 3-step visual setup wizard: (1) Select HK UGC University from `registry.py`, (2) Connect Gmail/LMS via OS Credential Manager, (3) Select Model Profile (**High Accuracy: Qwen4-35B** vs. **Laptop Low-VRAM: Nanbeige-3B / Distilled 3B–4B**).
   * Visual `doctor` health badges (Local LLM, GPU VRAM, SQLCipher, Egress Air-Gap, `audit_chain`).
5. **Security & AXON Inspector (Slide-Over Drawer):**
   * Live AXON node graph (`INBOX → QUARANTINE → AGENTGRAPH → VAULT`) over WebSockets (`websockets` installed in `pyproject.toml`).
   * Real-time cryptographic `audit_chain` viewer + **PCPD/TC260 Compliance Scorecard** + **DPP 6 Data Inspection/Erasure** panel.
   * **Judge Sandbox Mode (`DATA_LABEL=simulated`):** Exposes a **"Test Injection Attack"** button (pre-loaded poisoned email / bank CSV + custom payload input) so judges can watch live quarantine and audit logging in real time.

---

## 5. Hard-Shell Systems Security & HK Regulatory Compliance

### 5.1 OS & Cryptographic Hardening
* **OS-Level Egress Air-Gap:** Run the extraction/LLM worker in a zero-egress sandbox (Windows AppContainer / Firewall rule or `--network=none`) permitting outbound traffic *only* to `127.0.0.1:8080`. Add an automated pytest verifying the OS drops direct outbound sockets to external IPs.
* **Cryptographically Request-Bound T2 Approvals:** Every T2 approval card carries a short-lived HMAC-SHA256 / Ed25519 token binding `(action_type, exact_target, args_hash, policy_version, expires_at)`. Re-verified fail-closed upon click.
* **Zero-Secret Credential Broker:** Move `GMAIL_APP_PASSWORD` and optional `DISCORD_BOT_TOKEN` into Windows Credential Manager (`keyring` / DPAPI). The LLM worker and MCP adapters never inherit secret environment variables.
* **SQLCipher Encryption at Rest:** Encrypt `data/finance.db` with SQLCipher so `vault_status` reports `encrypted_at_rest=true`.
* **Independent Audit Verifier (`secretary audit verify`):** Verifies hash-chain continuity across `audit_chain` and exports a tamper-evident forensic bundle.

### 5.2 Hong Kong PCPD (Aug 2026) + TC260 + HKMA ART Compliance Engine
* **Live Compliance Scorecard (`secretary compliance-report`):** Maps every collector, model, permission tier, and store to the PCPD's 9 PDPO recommendations and the "Rule of Two" (no node combines untrusted input, private data and external side effects, except the T2S email send, where every send must show one owner approval of the exact message, owner-given recipients and a trusted source item).
* **Retention TTLs & Clean Exit (`secretary decommission --wipe`):** Configurable per-source TTLs (e.g., auto-purge raw mail bodies after 30 days) and a one-click shredder that wipes SQLite/SQLCipher DBs, FTS5 indexes, and DPAPI blobs, outputting a signed deletion receipt.
* **DPP 6 Inspection, Correction & Erasure Panel:** Lets users inspect verbatim source quotes, correct fields (logged to `item_revision`), or hard-delete all records from a sender/account.
* **Automation-Bias Telemetry:** Measures T2 approval latency; if a user approves repeatedly in `< 1.5s`, displays an explicit argument-diff confirmation modal.

---

## 6. High-Impact Capability & Commercial Expansions

1. **Local Multimodal Ingestion:** Local VLM (Qwen2.5-VL / Qwen3-VL) or OCR + layout parser for posters, slides, and receipts—feeding extracted text through `untrusted.py` before schema extraction.
2. **Weighted Academic Temporal Graph:** Links `Course → Syllabus Weight → Announcement Revision → Study Block`, auto-ranking 72h crunch clusters by GPA weight.
3. **Offline Cantonese/English Voice:** Local SenseVoice/Whisper + local TTS for 45-second morning voice briefings and voice-to-T2 commands (zero audio leaves the PC).
4. **Cross-Source Phishing & Contradiction Detector:** Correlates campus emails against Finance Vault statements and `registry.py` official domains to catch fake tuition/hall-fee FPS scams and duplicate charges.
5. **Institution Policy Pack (`policy.yaml`) & Campus Server Mode:** Declarative, signed policy file allowing any of the 8 HK UGC universities or enterprise teams to configure approved MCP connectors, retention TTLs, and on-premise vLLM endpoints.

---

## 7. Benchmark, Model & Demo Readiness

* **Real Gold-Label Expansion:** Expand `eval/real_gold.jsonl` from 13 to **60–100+ labeled real emails** via `eval.label_real_ui`, and fix `relative_date` deterministically using email `Date` headers + HK public holiday calendar.
* **3B–4B Specialist Distillation (Optional, Replaces 9B):** If training compute is used, distill/fine-tune a **3B–4B** model (< 4.5 GB VRAM) on bilingual campus mail, `optional_event_fp`, and messy PDFs rather than a slower 9B model.
* **External Red-Team Proof:** Run `AgentDojo` (`workspace` + `banking`) and `Promptfoo` / `AutoDojo` adaptive attacks comparing **Stock Model vs. Campus Secretary Harness**.
* **Hosted Zero-PII Judge Sandbox:** Deploy the React 19 SPA + FastAPI backed strictly by `data/sim_workstation.db` (`DATA_LABEL=simulated`) so judges have a clickable `可運行作品連結` with the live **"Test Injection Attack"** button.
* **1-Week Student Pilot:** Package the Tauri `.exe` (Low-VRAM mode) for 5–10 HK university students and collect anonymized precision/recall metrics and user quotes for the final deck.

---

## 8. Phased Implementation Plan (Preserving 459 Offline Tests)

| Phase | Scope | Key Deliverables |
| --- | --- | --- |
| **Phase A: Service Layer & Quick Fixes** | Decouple business logic from Discord; close `HANDOFF.md` U3 gaps. | Extract `secretary/services/` from `bot/commands.py`; install `websockets` & `sqlcipher3`; remove 12k PDF cutoff; wire `Private Cortex` with untrusted delimiters; fix `relative_date` deterministically. |
| **Phase B: AG-UI & Natural Language** | Build the unified API and safe intent router. | Add `POST /api/chat` (`ag-ui-protocol`), `intent_router.py` (closed Pydantic union), cryptographic T2 approval tokens, and automation-bias telemetry. |
| **Phase C: Unified React 19 SPA** | Replace read-only dashboard with full student workspace. | Build 4-view SPA + AXON slide-over drawer + Judge Sandbox attack simulator; serve from FastAPI at `127.0.0.1:8765/`. |
| **Phase D: Tauri v2 & Hard-Shell Security** | Package desktop app & OS-level defenses. | Tauri v2 Windows `.exe`, tray notifications, Windows Credential Manager broker, zero-egress extraction worker, `compliance-report`, `decommission --wipe`, `audit verify`. |
| **Phase E: Multimodal, Voice & MCP** | Add high-impact student features & enterprise wedge. | Local VLM/OCR poster/slide ingestion, GPA-weighted temporal graph, offline Cantonese/English voice, Frozen-Manifest MCP Gateway, `policy.yaml`. |
| **Phase F: External Eval & Submission** | Prove safety externally & ship contest pack. | `AgentDojo` + adaptive red-team adapter, 60–100+ real gold labels, hosted Judge Sandbox, 1-week student pilot, 3-min demo & ≤15-slide deck. |