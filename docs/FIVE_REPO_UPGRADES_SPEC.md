# Deskside — Five-Repo Upgrades Spec

**Date:** 30 December 2026  
**Status:** Implemented (U1–U5 clean-room modules & offline TDD verified; zero frozen prompt changes)  
**Scope:** Concrete, local-first upgrades inspired by five open-source repositories, adapted clean-room to Deskside's architecture, safety tiers (T0–T3 / T2S), and privacy guarantees.

---

## 1. Clean-Room & Licence Boundary

No code is copied from any AGPL-3.0 or proprietary binary project. Every item below is either a **clean-room reimplementation of an architectural pattern** or an **optional third-party Python dependency** installed only if the user opts in.

| Source Repository | Licence | How Deskside Uses It | Hard Boundary |
| --- | --- | --- | --- |
| `walidboulanouar/freefall` (v0.4.0) | Open-source | Clean-room patterns for computer-use safety, focus checks, instant shortcuts, obfuscated command rules, kill switch, and release provenance | No code copied; no cloud model routing; no AI voice replies |
| `vibheksoni/skydive-sdk` | MIT | Clean-room patterns for `UserInput` abort + `release_all`, frame-timestamp check, two-stage vision aiming, and T3 highlight cue | **Never** download, patch, or depend on OpenAI's `Skydive.exe` |
| `opendatalab/MinerU` (v4.5.6) | MinerU Open Source License (Apache-2.0 + conditions) | Optional local Python SDK dependency (`mineru>=4.0,<5`, `tier="basic"`, ONNX Runtime) with automatic fallback | Optional extra only; model download triggered explicitly during setup, never silently under `EGRESS_ENFORCE=true`; disclosed in `RESOURCE_DISCLOSURE.md` |
| `Ciao1019/kestray` (v0.0.3) | AGPL-3.0 | Clean-room hybrid notes-search pattern (SQLite FTS5 + optional local `llama.cpp` int8 vectors + OCR indexing) | **Never** bundle or copy Go/Kestray code; external read-only MCP/CLI connection only if user installs Kestray separately |
| `LewisOrton/tailremote` (v2.5.1) | AGPL-3.0 | Optional user-installed Tailscale companion workflow, plain-text CLI + `SKILL.md` pattern, and future virtual-display roadmap | **Never** copy or embed TailRemote code |

---

## 2. Non-Negotiable Deskside Invariants

Every upgrade in this spec must preserve all existing safety and privacy guarantees:
1. **Frozen prompts untouched:** Do not modify frozen prompts (`planner`, `app choice`, `missing-part check`, `mail reading`, `sorting`, `eligibility`, and the two chat router steps).
2. **100% local execution:** All inference, OCR, and embeddings run on `127.0.0.1` / local CPU/GPU. Non-loopback model URLs remain refused.
3. **Egress enforcement:** `EGRESS_ENFORCE=true` stays on by default. Any optional model download happens only via an explicit user-triggered setup action.
4. **Mutation & XSS guards:** Every mutating FastAPI endpoint uses `guard_mutation` (`X-Secretary-Request: 1`). Untrusted text renders strictly via `textContent`.
5. **Offline TDD:** Every module ships with offline unit tests using simulated fixtures only—never touching `data/secretary.db`, `data/finance.db`, or live accounts.

---

## 3. Upgrade Specifications

### U1 · Computer-Use Safety & Reliability Hardening
**Inspired by:** `walidboulanouar/freefall` (v0.4.0) and `vibheksoni/skydive-sdk`  
**Target files:** `secretary/agent_loop/`, `secretary/safety/message_facts.py`, `secretary/safety/phishing.py`

1. **Zero-LLM instant command grammar (~1 ms):**
   - Intercept simple, unambiguous local commands before calling the LLM: `scroll up/down`, `back`, `forward`, `reload`, `next tab`, `previous tab`, `zoom in/out`, `stop`.
   - Browser-specific shortcuts (`next tab`, `reload`, `back`, `forward`) execute **only** when the focused/target window is a recognized browser; otherwise fall back to the normal planner.
   - All instant commands still pass through the exact same permission gate (`gate.py`) and audit log.
2. **Focus & control verification before acting:**
   - Before typing or pressing `Enter`, re-read the active keyboard focus via Windows UI Automation; refuse the step if focus shifted to a different control or a foreground window occluded the target text field.
   - When a step references a control by both index and name, execute only if both still match the live accessibility tree; otherwise refuse and re-read instead of mis-clicking.
3. **Hard kill switch (`Esc`×2) & `UserInput` abort + `release_all`:**
   - Pressing `Esc` twice within `1.0 s` immediately aborts any active computer-use run.
   - Any real mouse movement (> small deadzone) or physical key press from the owner pauses/aborts the step with status `user_input`.
   - Every abort/error path calls `release_all()` to release `Ctrl`, `Alt`, `Shift`, and `Win` so no modifier key can remain stuck.
4. **Vision-fallback hardening (`Fara 1.5 4B`):**
   - **Password-field blackout:** Query Windows UI Automation for password/secure field bounding boxes and paint them solid black in memory before passing a screenshot to `Fara 1.5 4B`. If UIA fails on a sensitive window, refuse capture rather than leaking credentials.
   - **Frame-timestamp staleness check:** Reject click coordinates if the target window resized, moved, or changed title since the frame was captured.
   - **Two-stage aiming:** Optionally crop around the first predicted point and verify target alignment before clicking small controls.
5. **T3 on-screen highlight cue (Guide mode):**
   - When Deskside intentionally stops before a T3 blocked action (e.g., **Pay**, **Transfer**, **Submit**, **Sign in**), optionally draw a brief non-interactive highlight box around that button for 2–3 seconds so the user (especially older or less technical users) sees where to click themselves.
6. **Obfuscated Windows command detection:**
   - Extend deterministic safety/scam checks (`message_facts.py` / `gate.py`) to catch disguised delete/launch payloads in messages, `.bat` attachments, and command strings:
     - `cmd` caret obfuscation (`d^el`, `p^owershell`, `c^md`)
     - PowerShell backtick obfuscation (`` i`ex ``, `` r`m ``)
     - `%COMSPEC% /c` and `$env:ComSpec`
     - Short forms of PowerShell `-EncodedCommand` (`-enc`, `-ec`, `-en`)

**Offline test plan (`tests/test_cu_safety_upgrades.py`):**
- Instant command routing matches browser vs. non-browser focus rules and never bypasses `gate.py`.
- Focus drift and mismatched `(index, name)` control references are refused cleanly.
- `Esc`×2 within 1 s and simulated `UserInput` trigger abort and invoke `release_all()`.
- Password bounding boxes are masked to black pixels in an in-memory test bitmap.
- Obfuscated payloads (`d^el`, `%COMSPEC% /c del`, `-enc`, backticks) flag deterministically with `llm=None`.

---

### U2 · Optional Local Complex-Document Parser (MinerU 4.5)
**Inspired by:** `opendatalab/MinerU` (v4.5.6)  
**Target files:** `secretary/parsers/mineru_adapter.py` (new), `secretary/pipeline/scam_image.py`, finance vault PDF reader, notes indexer, `docs/submission/RESOURCE_DISCLOSURE.md`

1. **Adapter interface (`secretary/parsers/mineru_adapter.py`):**
   - `is_available() -> bool`: checks whether `mineru` (`>=4.0,<5`) is importable and its local `basic` ONNX model bundle (~400 MB) is already present on disk.
   - `parse_to_markdown(path_or_bytes, *, tier="basic", timeout_s=45) -> str | None`: runs local ONNX parsing in an isolated worker/temp memory buffer and returns clean Markdown (preserving tables and formulas). Returns `None` on timeout or unavailability so callers fall back seamlessly.
2. **Routing & fallback policy:**
   - **Default fast path:** Keep `pymupdf`, `python-docx`, and Windows `Windows.Media.Ocr` as the primary path for clean digital documents and offline tests.
   - **MinerU escalation (when installed & enabled):**
     - **Finance Vault (`data/vault_drop/`):** Multi-column or scanned bank statement PDFs where plain text extraction yields sparse/broken rows.
     - **Notes Search (`NOTES_DIR`):** Dense STEM/lecture PDFs with tables or equations, plus `.pptx`, `.wps`, and Apple iWork files.
     - **Screenshot Scam Check (`scam_image.py`):** Optional fallback when Windows OCR returns empty/garbled text on skewed phone photos.
3. **Egress & setup rules:**
   - Never trigger an automatic internet model download during `collect`, `scam-check-image`, or background runs.
   - Expose an explicit opt-in setup step (Settings → AI files → **Optional document parser (MinerU Basic, ~400 MB)**) that downloads and verifies weights only on owner click.

**Offline test plan (`tests/test_mineru_adapter.py`):**
- When `mineru` is absent, `is_available()` returns `False` and existing `pymupdf` / Windows OCR paths run unchanged.
- With a monkeypatched `mineru.parse`, scanned-PDF fallback returns Markdown tables and feeds cleanly into Finance Vault / Notes Search / Screenshot scam check.
- Timeout or parser error falls back gracefully without crashing the pipeline.

---

### U3 · Hybrid Local Notes Search (FTS5 + Optional Int8 Embeddings)
**Inspired by:** `Ciao1019/kestray` (v0.0.3 — clean-room)  
**Target files:** `secretary/notes/` (indexer & search), `secretary/store/` (SQLite schema)

1. **Two-stage local retrieval:**
   - **Stage 1 (instant, always on):** Existing SQLite FTS5 keyword search + bounded 2-character CJK scan (zero extra RAM, zero model dependency).
   - **Stage 2 (optional semantic boost):** Compute embeddings locally via `llama-server` (`127.0.0.1`) using an open-weight GGUF embedding model, store **int8-quantized** vectors in SQLite (`note_embedding` table), and merge top semantic hits with FTS5 scores via Reciprocal Rank Fusion (RRF).
2. **Broader local file coverage:**
   - Extend `NOTES_DIR` indexing beyond `.md`, `.txt`, `.pdf` to `.docx` and `.pptx` (and scanned PDFs via Windows OCR or U2 MinerU), keeping exact file + page/slide/line citations.
   - Folder remains strictly read-only; index clears cleanly if deleted.
3. **Optional external search companion (future):**
   - Document an opt-in read-only MCP client hook for users who separately install a local desktop search tool (e.g., Kestray), without bundling any external binary.

**Offline test plan (`tests/test_notes_hybrid.py`):**
- Quantize/dequantize int8 cosine similarity accuracy test on synthetic vectors.
- RRF merge ranks exact CJK matches and conceptual matches together with file/page citations preserved.
- With embeddings disabled or model offline, Stage 1 FTS5 returns normal results with zero errors.

---

### U4 · Tailscale Mobile Companion & Agent-Friendly CLI / Virtual Display
**Inspired by:** `LewisOrton/tailremote` (v2.5.1 — clean-room)  
**Target files:** `secretary/cli.py`, `README.md`, `docs/SKILL.md` (optional)

1. **Plain-text CLI + `SKILL.md` contract:**
   - Add `secretary status --plain` outputting concise, stable key-value lines (model status, Chrome status, last collect time, pending approvals count, egress status—never secrets or mail bodies) so external scripts or agents can inspect Deskside cleanly.
   - Publish a short `SKILL.md` describing Deskside's read-only CLI commands and local boundaries.
2. **Optional Tailscale remote-access guide (no code bundled):**
   - Document how users who already run Tailscale (used for optional AI group chat) can pair Deskside with a user-installed P2P remote viewer over their own tailnet instead of exposing Deskside to the public internet.
3. **Virtual-display background isolation (post-submission roadmap):**
   - Explore running background Windows computer-use sessions on a secondary virtual display driver so visual fallback tasks never appear on the user's primary monitor.

**Offline test plan (`tests/test_cli_status_plain.py`):**
- `secretary status --plain` exits 0 on a simulated DB, emits stable `key=value` lines, and never leaks tokens, paths with secrets, or message bodies.

---

### U5 · Release Provenance & IT Verification
**Inspired by:** `walidboulanouar/freefall` (v0.4.0)  
**Target files:** `.github/workflows/desktop-release.yml`, `docs/submission/SECURITY_FOR_IT.md`

1. **Checksums & SBOM in release workflow:**
   - Generate `SHA256SUMS.txt` for every Windows `.exe` / macOS `.dmg` build artifact in CI.
   - Generate a CycloneDX/SPDX SBOM from the pinned Python + Tauri dependencies and attach it to each GitHub Release.
2. **IT documentation:**
   - Add a 3-line verification section in `docs/submission/SECURITY_FOR_IT.md` showing school/enterprise IT how to verify installer hashes and inspect the SBOM offline.

---

## 4. Recommended Implementation Order

| Phase | Items | Effort | Why |
| --- | --- | --- | --- |
| **Phase 1 (Before 3 Jan 2027)** | U1.2 (focus/control checks), U1.3 (`Esc`×2 + `UserInput` abort + `release_all`), U1.6 (obfuscated Windows command rules), U5 (`SHA256SUMS` in release workflow) | Low (1–2 hours) | Highest safety & demo impact, zero extra model downloads, zero risk to frozen prompts |
| **Phase 2 (Optional before 3 Jan)** | U1.1 (zero-LLM instant shortcuts), U2 (`mineru_adapter.py` optional fallback) | Medium | Nice quality boost if training & demo video are already locked |
| **Phase 3 (Post-submission)** | U1.4–U1.5 (password blackout + T3 highlight overlay), U3 (int8 semantic notes search), U4 (plain CLI + virtual display) | Medium–High | Keeps submission clean and avoids introducing last-minute UI/VRAM complexity |
