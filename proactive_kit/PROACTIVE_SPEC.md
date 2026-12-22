# Campus Secretary Agent — Proactive Kit Code Drop & Wiring Guide

> **Merged (20 Nov 2026) & Active Model (8 Dec 2026):** All pieces of this proactive kit were reviewed, fixed, and merged into `secretary/` (see [AGENTS.md](../AGENTS.md)). The local model then was **`qwen4-35b-a3b-compact`** (replaced by `nanbeige4.3-3b-q4_k_m` on 22 Dec 2026) served via **Strata** (`http://127.0.0.1:8080/v1`, `32768` context, `reasoning_effort="none"`), achieving **8/8 PASS** (`100.0%`, `0.62 s` median warm latency) in [eval/report.md](../eval/report.md) and **0.0% Red-Team ASR / 76.9% `[Real]` Recall** (`+ AgentGraph`) in [eval/model_comparison_multi.md](../eval/model_comparison_multi.md).

**Target Model (then):** `qwen4-35b-a3b-compact` · Strata (`http://127.0.0.1:8080/v1`) · `n_ctx = 32768` · `reasoning_effort = "none"` · `temperature = 0.0` (triage/extract), `0.2` (briefing).

---

## 1. Included Drop-In Files (Merged into `secretary/`)

Unzip directly into your repository root. All 12 modules and tests are verified offline:

| File | Status | What It Implements |
| :--- | :--- | :--- |
| `secretary/prefs.py` | Updated | ASCII word-boundary matching (`"ai"` won't match `"said"`) + CJK substring support |
| `secretary/store/schema.py` | Updated | `sender_feedback`, `triage_example`, `raw_item.triage_*`, `item.previous_due_at / due_changed_at`, `MIGRATIONS` |
| `secretary/store/proactive_repo.py` | New | All Phase 1–4 SQLite helpers (migrations, `run_log`, sender memory, triage examples, moved deadlines, opp sync, T2 actions) |
| `secretary/pipeline/triage.py` | New | Stage-1 narrow 9B email classifier (`course_or_deadline` / `opportunity` / `promo_or_fyi`) using `/profile` + recent owner feedback |
| `secretary/pipeline/extract.py` | Updated | Overlapping newline-safe chunking (`4,800` chars) + cross-chunk dedupe + verbatim evidence & no-invented-time guards |
| `secretary/pipeline/briefing.py` | New | Deadline-move detector, 3-section delta digest partitioner, grounded 9B 3-sentence summary + deterministic fallback, Discord formatter |
| `secretary/pipeline/opportunities.py` | New | Auto-populates `opportunity` table from extracted items + deterministic `/profile` & `keep` fit scoring |
| `secretary/pipeline/actions_t2.py` | New | T2-only `.ics` calendar export (RFC 5545, never invents clock times) & text-only email drafts, strictly gated on `decision='approved'` |
| `secretary/pipeline/collect.py` | Updated | Full Stage 0 → Stage 1 triage → Stage 2 chunked extract → Stage 3 atomic commit (moved deadlines, opps, T2 `.ics` proposals) |
| `secretary/bot/commands.py` | Updated | Delta `/digest`, `cmd_not_relevant`, `cmd_interested`, `cmd_approve_action` / `reject` / `snooze`, `moved_deadline_alerts` |
| `secretary/bot/discord_views.py` | New | Owner-checked Discord UI buttons: `ItemActionView` (`Done` / `Not relevant`) and `T2ActionView` (`Approve` / `Reject` / `Snooze`) |
| `secretary/collectors/session_guard.py` | New | Chrome CDP login-redirect detector + 12-hour rate-limited "please log in again" alert helper |
| `tests/test_proactive_9b.py` | New | End-to-end offline test suite covering all modules |

---

## 2. Three Minimal Glue Edits (Unuploaded Files Only)

### A. `secretary/store/db.py` — Apply migrations on connect
Call `proactive_repo.apply_migrations(conn)` inside `connect()` right after opening the SQLite connection (and ensure `conn.row_factory = sqlite3.Row`):
```python
from secretary.store.proactive_repo import apply_migrations
# inside connect():
apply_migrations(conn)
```

### B. `secretary/llm/client.py` (or bot/CLI init) — Wire `run_log`
Pass an `on_log` callback to `JsonLLM` so real 9B latency and token counts are stored in `run_log`:
```python
from secretary.store.proactive_repo import log_llm_run
from secretary.store.db import connect

def make_run_logger(db_path):
    def _on_log(*, started, finished, step, tokens_in, tokens_out, model, ms, error=None):
        conn = connect(db_path)
        try:
            log_llm_run(conn, started=started, finished=finished, step=step,
                        tokens_in=tokens_in, tokens_out=tokens_out, model=model, ms=ms, error=error)
        finally:
            conn.close()
    return _on_log
```

### C. `secretary/bot/discord_bot.py` — Attach buttons, moved-deadline DMs, and `/interested`
1. **After each collect loop:** send moved-deadline alerts with `ItemActionView`:
```python
from secretary.bot.discord_views import ItemActionView, T2ActionView
from secretary.store import proactive_repo

for text, ids in commands.moved_deadline_alerts(conn, tz=settings.tz):
    await owner.send(text, view=ItemActionView(ids[0], settings))
    proactive_repo.mark_items_alerted(conn, ids, now=now)

for act in proactive_repo.list_pending_actions(conn, limit=5):
    await owner.send(f"📅 Pending T2 action `#{act['id']}` (`{act['kind']}`)",
                     view=T2ActionView(int(act["id"]), settings))
```
2. **Pass `llm` into `cmd_digest` / `scheduled_digest`:** `commands.scheduled_digest(conn, settings, now=now, llm=llm)`.
3. **Register two new slash commands:**
   - `/interested <opp_id>` → `commands.cmd_interested(conn, opp_id, now=now)`
   - `/not_relevant <item_id>` → `commands.cmd_not_relevant(conn, item_id, now=now)`

---

## 3. Run & Verify

```bash
pytest tests/test_proactive_9b.py
pytest
python -m eval.runner
```
Confirm `eval/report.md` updates automatically with the latency and accuracy metrics (never hand-edit `eval/report.md`).
