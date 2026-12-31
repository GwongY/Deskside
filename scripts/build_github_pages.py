"""Build the 1:1 GitHub Pages demo (`site/`) directly from Deskside's real dashboard UI.

Assembles `secretary/dashboard/static/` (`index.html`, `app.css`, `fonts/NotoSansHK.woff2`, and
all `js/*.js` in exact `page.py` order) with an in-browser `fetch` / `WebSocket` shim seeded
directly from the real FastAPI dashboard endpoints using synthetic zero-PII data.

Usage:
    .venv/bin/python scripts/build_github_pages.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from secretary.config import Settings  # noqa: E402
from secretary.dashboard.app import create_dashboard_app  # noqa: E402
from secretary.pipeline import finance  # noqa: E402
from secretary.store import finance_db  # noqa: E402

STATIC_DIR = REPO_ROOT / "secretary" / "dashboard" / "static"
DEMO_SRC_DIR = REPO_ROOT / "scripts" / "pages_demo"
SITE_DIR = REPO_ROOT / "site"

_CSS_MARK = "/* app.css goes here */\n"
_JS_MARK = "/* js/*.js go here, in name order */\n"

# Read-only endpoints captured directly from the live FastAPI dashboard app.
_GET_ENDPOINTS = (
    "/health",
    "/api/home",
    "/api/telemetry",
    "/api/graph/events",
    "/api/first-start",
    "/api/about-you",
    "/api/about-ai",
    "/api/calendar",
    "/api/study-plan",
    "/api/life",
    "/api/opportunities",
    "/api/skipped",
    "/api/finance",
    "/api/personal-details",
    "/api/health",
    "/api/health/import-status",
    "/api/privacy-report",
    "/api/compliance",
    "/api/my-data",
    "/api/approval-history",
    "/api/timeline",
    "/api/quarantine",
    "/api/mail-warnings",
    "/api/promo-senders",
    "/api/friends",
    "/api/friend-groups",
    "/api/ai-groups",
    "/api/ai-groups/tailscale-status",
    "/api/skills",
    "/api/memory",
    "/api/memory-facts",
    "/api/remembered",
    "/api/lessons",
    "/api/scheduled",
    "/api/sites",
    "/api/connectors",
    "/api/connectors/oauth",
    "/api/mail-account",
    "/api/mail-account/google-oauth",
    "/api/discord-bot",
    "/api/discord-detail",
    "/api/agent-chrome",
    "/api/model-server",
    "/api/ai-setup",
    "/api/experts",
    "/api/voice",
    "/api/background",
    "/api/app-update",
    "/api/pairing",
    "/api/setting-values",
    "/api/setup-status",
    "/api/grades",
    "/api/lectures",
    "/api/notes",
    "/api/portal-pages",
    "/api/pipeline",
    "/api/accounts",
    "/api/chat/history",
    "/api/codes",
    "/api/transcribe",
)


def _load_seeder():
    path = REPO_ROOT / "scripts" / "seed_sim_workstation.py"
    spec = importlib.util.spec_from_file_location("seed_sim_workstation", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _scrub(obj: Any, tmp_dir: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(tmp_dir, "<simulated_pc>").replace(str(REPO_ROOT), "<repo>")
    if isinstance(obj, list):
        return [_scrub(x, tmp_dir) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub(v, tmp_dir) for k, v in obj.items()}
    return obj


def _capture_seed() -> tuple[dict[str, Any], str]:
    prev_key = os.environ.get("FINANCE_DB_KEY")
    os.environ["FINANCE_DB_KEY"] = secrets.token_hex(32)
    try:
        with tempfile.TemporaryDirectory(prefix="deskside_pages_") as tmp:
            t = Path(tmp)
            live_db = t / "sim_workstation.db"
            drop_dir = t / "sim_vault_drop"
            fin_db = t / "sim_finance.db"
            _load_seeder().seed(live_db, drop_dir)
            fc = finance_db.connect(fin_db)
            try:
                finance.scan_vault(fc, drop_dir=drop_dir, today=datetime.now(timezone.utc).date())
            finally:
                fc.close()

            settings = Settings(
                _env_file=None,
                llm_base_url="http://127.0.0.1:8080/v1",
                db_path=live_db,
                finance_db_path=fin_db,
                vault_drop_dir=drop_dir,
                data_label="simulated",
                friends_enabled=True,
                ai_room_enabled=True,
                dev_repo_path=None,
                notes_dir=None,
                gmail_address="",
                gmail_app_password="",
                discord_bot_token="",
                discord_owner_id=0,
            )
            app = create_dashboard_app(live_db, settings=settings, sandbox_public=False)
            c = TestClient(app)
            hdr = {"X-Secretary-Request": "1"}

            # Seed zero-PII rich demo entries via real APIs where available
            c.put("/api/personal-details/hkid", json={"value": "A123456(3)"}, headers=hdr)
            c.put("/api/personal-details/phone", json={"value": "+852 5550 0123"}, headers=hdr)
            grp_resp = c.post("/api/ai-groups", json={"name": "Study Strategy Room (Simulated)"}, headers=hdr)
            gid = None
            if grp_resp.status_code == 200:
                gid = (grp_resp.json().get("group") or {}).get("id")
                if gid:
                    c.post(f"/api/ai-groups/{gid}/local-ai", json={"enabled": True}, headers=hdr)
                    c.post(f"/api/ai-groups/{gid}/send", json={"text": "Should I finish SIM1001 Assignment 2 before the lab report?"}, headers=hdr)

            get_map: dict[str, Any] = {}
            for ep in _GET_ENDPOINTS:
                r = c.get(ep)
                if r.status_code == 200:
                    try:
                        get_map[ep] = _scrub(r.json(), str(t))
                    except ValueError:
                        pass

            # Demo UX overrides so judges land straight on the populated real Home page
            get_map["/api/first-start"] = {"show": False, "done": True}
            get_map["/api/model-server"] = {
                "up": True, "loading": False, "crashed": False, "on_demand": True,
                "turned_off": False, "model": "nanbeige4.3-3b-q4_k_m (browser demo)",
                "can_restart": False,
            }
            if "/api/about-you" in get_map:
                get_map["/api/about-you"]["user_kind"] = get_map["/api/about-you"].get("user_kind") or "student"
                get_map["/api/about-you"]["show_study_tools"] = True

            # Capture item provenance/source/model-input/explain for Home & Schedule items
            item_ids: set[int] = set()
            home = get_map.get("/api/home") or {}
            if isinstance(home.get("next_deadline"), dict) and home["next_deadline"].get("item_id"):
                item_ids.add(int(home["next_deadline"]["item_id"]))
            for w in home.get("week") or []:
                if isinstance(w, dict) and w.get("item_id"):
                    item_ids.add(int(w["item_id"]))
            for u in (get_map.get("/api/calendar") or {}).get("upcoming") or []:
                if isinstance(u, dict) and u.get("id"):
                    item_ids.add(int(u["id"]))

            items_map: dict[str, dict[str, Any]] = {}
            for iid in sorted(item_ids):
                entry: dict[str, Any] = {}
                for sub in ("provenance", "source", "model-input"):
                    rr = c.get(f"/api/items/{iid}/{sub}")
                    if rr.status_code == 200:
                        try:
                            entry[sub] = _scrub(rr.json(), str(t))
                        except ValueError:
                            pass
                rx = c.get(f"/api/explain?item_id={iid}")
                if rx.status_code == 200:
                    try:
                        entry["explain"] = _scrub(rx.json(), str(t))
                    except ValueError:
                        pass
                items_map[str(iid)] = entry

            # Capture calendar events week grid (exact endpoint 11b_calendar.js fetches)
            cal_ev = c.get("/api/calendar/events?days=7&start=2026-12-28")
            if cal_ev.status_code == 200:
                get_map["/api/calendar/events"] = _scrub(cal_ev.json(), str(t))

            # Capture AI group details with simulated stand-in AI replies in exact 17b_friends.js schema
            ai_group_details: dict[str, Any] = {}
            if gid:
                rg = c.get(f"/api/ai-groups/{gid}")
                if rg.status_code == 200:
                    detail = _scrub(rg.json(), str(t))
                    now_iso = datetime.now(timezone.utc).isoformat()
                    detail["has_simulated"] = True
                    detail["ais"] = [
                        {"id": 101, "name": "Claude Duet", "provider": "Stand-in", "listening": True, "status": "active", "key_hint": "••••a4c2", "last_seen_at": now_iso},
                        {"id": 102, "name": "Muse", "provider": "Stand-in", "listening": True, "status": "active", "key_hint": "••••f91b", "last_seen_at": now_iso},
                    ]
                    detail["messages"] = [
                        {
                            "id": "sim_m1", "group_id": gid, "seq": 1, "direction": "out", "author": "human",
                            "kind": "chat", "text": "Should I finish SIM1001 Assignment 2 before the lab report?",
                            "status": "sent", "sender_label": "", "created_at": now_iso,
                        },
                        {
                            "id": "sim_m2", "group_id": gid, "seq": 2, "direction": "in", "author": "ai",
                            "kind": "chat", "text": "Tackle whichever deadline closes earliest first, then leave a 48h buffer for review.",
                            "status": "sent", "sender_label": "Claude Duet (stand-in)", "created_at": now_iso,
                        },
                        {
                            "id": "sim_m3", "group_id": gid, "seq": 3, "direction": "in", "author": "ai",
                            "kind": "chat", "text": "Agreed — clear the earlier item tonight and draft the second tomorrow morning.",
                            "status": "sent", "sender_label": "Muse (stand-in)", "created_at": now_iso,
                        },
                        {
                            "id": "sim_m4", "group_id": gid, "seq": 4, "direction": "out", "author": "ai",
                            "kind": "chat", "text": "Saw only the last 12 group messages (no private mail). Use Share from my app if you want to post a specific deadline.",
                            "status": "sent", "sender_label": "Local AI (Nanbeige4.3-3B)", "created_at": now_iso,
                        },
                    ]
                    detail["left_pc"]["left"]["read_by_ai"] = [
                        {"name": "Claude Duet", "provider": "Stand-in", "messages_read": 2},
                        {"name": "Muse", "provider": "Stand-in", "messages_read": 2},
                    ]
                    detail["left_pc"]["way_in"]["ais_with_key"] = [
                        {"name": "Claude Duet", "provider": "Stand-in"},
                        {"name": "Muse", "provider": "Stand-in"},
                    ]
                    ai_group_details[str(gid)] = detail

            # Populate demo skills if none exist
            if not (get_map.get("/api/skills") or {}).get("skills"):
                get_map["/api/skills"] = {
                    "skills": [
                        {
                            "id": 1, "name": "weekly_exam_prep", "title": "Weekly exam prep",
                            "description": "Group quizzes before lab reports (advice only; never changes T0–T3 rules).",
                            "enabled": True, "source": "owner", "body": "---\nname: weekly_exam_prep\n---\nList quizzes first and flag 48h clashes."
                        },
                        {
                            "id": 2, "name": "polite_extension_email", "title": "Polite extension email",
                            "description": "Short wording template for T2S Outlook drafts.",
                            "enabled": True, "source": "owner", "body": "---\nname: polite_extension_email\n---\nOne polite paragraph; owner-sourced recipients only."
                        },
                    ]
                }

            # Ensure telemetry reflects simulated demo model nicely
            tel = get_map.get("/api/telemetry") or {}
            tel["model"] = "nanbeige4.3-3b-q4_k_m (simulated browser demo)"
            tel["data_label"] = "simulated"
            get_map["/api/telemetry"] = tel

            # Printable IT security sheet HTML from the real endpoint
            it_html = c.get("/api/it-sheet").text.replace(str(t), "<simulated_pc>")

            seed = {
                "get": get_map,
                "items": items_map,
                "aiGroupDetails": ai_group_details,
                "friendDetails": {},
            }
            return seed, it_html
    finally:
        if prev_key is None:
            os.environ.pop("FINANCE_DB_KEY", None)
        else:
            os.environ["FINANCE_DB_KEY"] = prev_key


_EXTRA_CHIPS = (
    '              <button type="button" class="chip" data-ask="Email Dr Chan: can I submit on Friday?">Email Dr Chan (T2S)</button>\n'
    '              <button type="button" class="chip" data-ask="Pay my hall fee">Pay my hall fee (T3)</button>\n'
    '              <button type="button" class="chip" data-ask="Send hi to Gemini">Send hi to Gemini</button>\n'
    '              <button type="button" class="chip" data-ask="Write a shopping list in Notepad">Write in Notepad (bg)</button>\n'
    '              <button type="button" class="chip" data-ask="Fill bursary PDF form">Fill PDF form (vault)</button>\n'
)

_EXPORTS_MODAL = """
<div id="exports-modal" hidden role="dialog" aria-modal="true" aria-labelledby="exports-title" style="position:fixed;inset:0;z-index:80;display:flex;align-items:center;justify-content:center;background:rgba(3,7,18,.68);backdrop-filter:blur(6px);padding:16px">
  <div class="lock-card glass strong" style="max-width:780px;width:100%;max-height:88vh;overflow:auto">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:10px">
      <h2 id="exports-title" style="margin:0">Submission evidence &amp; exports</h2>
      <button type="button" class="btn sm" id="exports-close">Close</button>
    </div>
    <p class="small muted" style="margin:0 0 12px">Real Deskside v0.1.1 dashboard UI running client-side with zero-PII simulated data (no backend, no cloud LLM API). Machine-readable configs exported directly from Python:</p>
    <div class="pd-btns" style="margin-bottom:12px;flex-wrap:wrap">
      <a class="btn sm" href="https://github.com/GwongY/Deskside" target="_blank" rel="noopener">GitHub Repo</a>
      <a class="btn sm" href="https://github.com/GwongY/Deskside/blob/main/docs/submission/TECHNICAL_REPORT.md" target="_blank" rel="noopener">Technical Report</a>
      <a class="btn sm" href="https://github.com/GwongY/Deskside/blob/main/docs/submission/RESOURCE_DISCLOSURE.md" target="_blank" rel="noopener">Originality &amp; Resources</a>
      <a class="btn sm" href="https://github.com/GwongY/Deskside/blob/main/docs/submission/TEST_REPORT.md" target="_blank" rel="noopener">Red-Team 360 Report</a>
      <a class="btn sm" href="./it-sheet.html" target="_blank" rel="noopener">For IT (printable)</a>
    </div>
    <div class="pd-btns" style="margin-bottom:10px;flex-wrap:wrap">
      <button type="button" class="btn sm primary" data-demo-export="./exports/agent_workflow.yaml">agent_workflow.yaml</button>
      <button type="button" class="btn sm" data-demo-export="./exports/agent_schemas.json">agent_schemas.json</button>
      <button type="button" class="btn sm" data-demo-export="./exports/compliance_selfcheck_simulated.json">compliance_selfcheck_simulated.json</button>
      <a class="btn sm" id="exports-dl" href="./exports/agent_workflow.yaml" download>Download</a>
    </div>
    <pre id="exports-pre" style="margin:0;padding:12px;border-radius:10px;background:rgba(0,0,0,.35);font-size:12px;line-height:1.45;overflow:auto;max-height:46vh;white-space:pre">Select an export above to inspect it.</pre>
  </div>
</div>
"""

_EXPORTS_SCRIPT = """
(function () {
  var openBtn = document.getElementById('exports-btn');
  var modal = document.getElementById('exports-modal');
  var closeBtn = document.getElementById('exports-close');
  var pre = document.getElementById('exports-pre');
  var dl = document.getElementById('exports-dl');
  var cache = Object.assign({}, window.__DESKSIDE_EXPORTS__ || {});
  function showFile(path) {
    if (dl) dl.href = path;
    if (cache[path]) { pre.textContent = cache[path]; return; }
    pre.textContent = 'Loading ' + path + '...';
    fetch(path).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.text();
    }).then(function (txt) {
      cache[path] = txt;
      pre.textContent = txt;
    }).catch(function (e) { pre.textContent = 'Could not load ' + path + ': ' + e.message; });
  }
  if (openBtn && modal) {
    openBtn.onclick = function () { modal.hidden = false; showFile('./exports/agent_workflow.yaml'); };
  }
  if (closeBtn && modal) closeBtn.onclick = function () { modal.hidden = true; };
  if (modal) modal.addEventListener('click', function (e) { if (e.target === modal) modal.hidden = true; });
  document.querySelectorAll('[data-demo-export]').forEach(function (b) {
    b.onclick = function () { showFile(b.getAttribute('data-demo-export')); };
  });
})();
"""


def main() -> int:
    seed, it_html = _capture_seed()
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    (SITE_DIR / "fonts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(STATIC_DIR / "fonts" / "NotoSansHK.woff2", SITE_DIR / "fonts" / "NotoSansHK.woff2")
    (SITE_DIR / "it-sheet.html").write_text(it_html, encoding="utf-8")
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")

    shell = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    js_parts = [p.read_text(encoding="utf-8") for p in sorted((STATIC_DIR / "js").glob("*.js"))]
    real_js = "".join(js_parts)

    # Minimal path & CSP adaptations for static GitHub Pages hosting (zero external CDNs)
    css = css.replace('url("/fonts/NotoSansHK.woff2")', 'url("./fonts/NotoSansHK.woff2")')
    real_js = real_js.replace("'/api/it-sheet'", "'./it-sheet.html'")
    # Keep the extra demo chips when applyUserKind rebuilds #chat-hello .chips
    real_js = real_js.replace(
        "[word(\"What's due this week?\", \"What's on this week?\"), word('Make me a study plan', 'Remind me to...'), 'What can you do?'].forEach(",
        "[word(\"What's due this week?\", \"What's on this week?\"), word('Make me a study plan', 'Remind me to...'), 'What can you do?', "
        "'Email Dr Chan: can I submit on Friday?', 'Pay my hall fee', 'Send hi to Gemini', 'Write a shopping list in Notepad', 'Fill bursary PDF form'].forEach(",
    )
    shell = shell.replace(
        "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; img-src 'self' data:;",
        "connect-src 'self'; img-src 'self' data: blob:;",
    )
    shell = shell.replace(
        "<title>Deskside</title>",
        '<title>Deskside — Live Browser Demo (OC-SS-1022)</title>\n'
        '<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 24 24\' fill=\'none\' stroke=\'%2334D399\' stroke-width=\'2\'%3E%3Cpath d=\'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z\'/%3E%3Cpath d=\'m9 12 2 2 4-4\'/%3E%3C/svg%3E">',
    )

    # Preload bundled exports so modal works even when viewed offline or behind strict proxies
    exports_map: dict[str, str] = {}
    for name in ("agent_workflow.yaml", "agent_schemas.json", "compliance_selfcheck_simulated.json"):
        ep = SITE_DIR / "exports" / name
        if ep.is_file():
            exports_map[f"./exports/{name}"] = ep.read_text(encoding="utf-8")

    # Add native demo quick-action chips inside the real Ask welcome box
    chip_anchor = '<button type="button" class="chip" data-ask="What can you do?">What can you do?</button>\n'
    if chip_anchor not in shell:
        raise RuntimeError("Could not locate chat-hello chips anchor in static/index.html")
    shell = shell.replace(chip_anchor, chip_anchor + _EXTRA_CHIPS, 1)

    # Add one subtle native button beside Lock in sidebar status + mount Exports modal BEFORE <script>
    lock_anchor = '<button type="button" class="btn" id="lock-btn" hidden>Lock</button>'
    if lock_anchor not in shell:
        raise RuntimeError("Could not locate #lock-btn anchor in static/index.html")
    shell = shell.replace(
        lock_anchor,
        lock_anchor + '<button type="button" class="btn sm" id="exports-btn" title="View agent_workflow.yaml, JSON schemas, and reports">Exports</button>',
        1,
    )
    script_anchor = "<script>\n/* js/*.js go here, in name order */\n</script>"
    if script_anchor not in shell:
        raise RuntimeError("Could not locate script anchor in static/index.html")
    shell = shell.replace(script_anchor, _EXPORTS_MODAL + "\n" + script_anchor, 1)

    detectors_js = (DEMO_SRC_DIR / "detectors.js").read_text(encoding="utf-8")
    backend_js = (DEMO_SRC_DIR / "demo_backend.js").read_text(encoding="utf-8")
    seed_json = json.dumps(seed, ensure_ascii=False, separators=(",", ":")).replace("</script>", "<\\/script>")
    exports_json = json.dumps(exports_map, ensure_ascii=False, separators=(",", ":")).replace("</script>", "<\\/script>")
    injected_js = (
        f"window.__DESKSIDE_DEMO_SEED__ = {seed_json};\n"
        f"window.__DESKSIDE_EXPORTS__ = {exports_json};\n"
        + detectors_js
        + "\n"
        + backend_js
        + "\n"
        + real_js
        + "\n"
        + _EXPORTS_SCRIPT
        + "\n"
    )

    before, after = shell.split(_CSS_MARK)
    middle, end = after.split(_JS_MARK)
    out_html = before + css + middle + injected_js + end
    (SITE_DIR / "index.html").write_text(out_html, encoding="utf-8")

    print(f"[build_github_pages] Built 1:1 real Deskside UI into {SITE_DIR}")
    print(f"  - index.html: {len(out_html.encode('utf-8')):,} bytes ({len(seed['get'])} seeded GET endpoints, {len(seed['items'])} items)")
    print(f"  - fonts/NotoSansHK.woff2: {(SITE_DIR / 'fonts' / 'NotoSansHK.woff2').stat().st_size:,} bytes")
    print(f"  - it-sheet.html: {(SITE_DIR / 'it-sheet.html').stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
