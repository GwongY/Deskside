"""100% local browser UI to build eval/real_gold.jsonl without messy terminal prompts.

Binds strictly to 127.0.0.1, reads data/secretary.db read-only, makes zero external
network requests (no CDNs), and writes the exact same JSONL schema as eval/label_real.py.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from eval.label_real import load_labeled_ids

_TRACKING_URL_RE = re.compile(r"https?://(?:t|servpage)\.edm\.polyu\.edu\.hk/[^\s)\]>\"']+")
_GENERIC_URL_RE = re.compile(r"\((https?://[^)\s]+)\)")
_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def clean_email_preview(raw_text: str) -> str:
    """Strip noisy PolyU EDM tracking URLs and collapse blank lines for readability."""
    text = _TRACKING_URL_RE.sub("[tracking-link]", raw_text)
    text = _GENERIC_URL_RE.sub(
        lambda m: "" if len(m.group(1)) > 70 else f" ({m.group(1)})",
        text,
    )
    lines = [line.rstrip() for line in text.splitlines()]
    collapsed = _MULTI_BLANK_RE.sub("\n\n", "\n".join(lines))
    return collapsed.strip()


def load_todo_items(db_path: Path, out_path: Path, limit: int) -> tuple[list[dict[str, Any]], int]:
    """Return (unlabeled_items, already_labeled_count) from SQLite read-only."""
    seen = load_labeled_ids(out_path)
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, fetched_at, title, body_text FROM raw_item WHERE label = 'real' ORDER BY id DESC"
        ).fetchall()
    finally:
        conn.close()

    todo: list[dict[str, Any]] = []
    for row in rows:
        rid = int(row["id"])
        if rid in seen:
            continue
        title = (row["title"] or "").strip()
        body = (row["body_text"] or "").strip()
        raw_text = f"Subject: {title}\n\n{body}"
        todo.append(
            {
                "raw_item_id": rid,
                "fetched_at": row["fetched_at"] or "",
                "title": title or "(no subject)",
                "raw_text": raw_text,
                "clean_text": clean_email_preview(raw_text),
            }
        )
        if len(todo) >= limit:
            break
    return todo, len(seen)


def format_due_fields(
    date_str: str, time_str: str, time_known: bool | None = None
) -> tuple[str, str | None, bool]:
    """Format HTML date + optional time into (due_at, due_time, time_known), forcing due_time=None when untimed."""
    d = date_str.strip()
    t = time_str.strip()
    if not d:
        return "", None, False
    if time_known is False or not t:
        return d, None, False
    hhmm = t[:5]
    iso_t = f"{t}:00" if len(t) == 5 else t
    return f"{d}T{iso_t}+08:00", hhmm, True


def format_due_iso(date_str: str, time_str: str) -> tuple[str, bool]:
    """Format HTML date + optional time inputs into HKT ISO-8601 and time_known."""
    due_at, _due_time, known = format_due_fields(date_str, time_str)
    return due_at, known


def load_edit_non_noise_items(out_path: Path, limit: int) -> tuple[list[dict[str, Any]], int]:
    """Load already-labeled non-noise records from eval/real_gold.jsonl for deadline editing."""
    if not out_path.exists():
        return [], 0
    all_records: list[dict[str, Any]] = []
    for line in out_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            all_records.append(json.loads(line))

    todo: list[dict[str, Any]] = []
    for rec in all_records:
        if rec.get("gold_triage") == "noise":
            continue
        raw_text = rec.get("raw_text", "")
        first_line = raw_text.splitlines()[0] if raw_text else ""
        title = first_line.removeprefix("Subject: ").strip() or "(no subject)"
        deadlines_ui: list[dict[str, str]] = []
        for dl in rec.get("gold_deadlines") or []:
            due_at = str(dl.get("due_at") or "")
            date_part = due_at[:10] if len(due_at) >= 10 else ""
            time_part = ""
            if dl.get("time_known") and "T" in due_at and len(due_at) >= 16:
                time_part = due_at[11:16]
            deadlines_ui.append(
                {
                    "date": date_part,
                    "time": time_part,
                    "course": str(dl.get("course") or ""),
                    "title": str(dl.get("title") or ""),
                }
            )
        todo.append(
            {
                "raw_item_id": int(rec["raw_item_id"]),
                "fetched_at": rec.get("sent_at", ""),
                "title": title,
                "raw_text": raw_text,
                "clean_text": clean_email_preview(raw_text),
                "current_triage": rec.get("gold_triage", "keep"),
                "existing_deadlines": deadlines_ui,
            }
        )
        if len(todo) >= limit:
            break
    return todo, len(all_records)


def upsert_gold_record(out_path: Path, record: dict[str, Any]) -> None:
    """Update an existing raw_item_id in-place, or append if not present."""
    rid = int(record["raw_item_id"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not out_path.exists():
        out_path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    lines = [line for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    updated = False
    new_lines: list[str] = []
    for line in lines:
        existing = json.loads(line)
        if int(existing.get("raw_item_id", -1)) == rid:
            new_lines.append(json.dumps(record, ensure_ascii=False))
            updated = True
        else:
            new_lines.append(json.dumps(existing, ensure_ascii=False))
    if not updated:
        new_lines.append(json.dumps(record, ensure_ascii=False))
    out_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def build_gold_record(item: dict[str, Any], decision: str, deadlines: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a record matching eval/label_real.py's JSONL schema."""
    valid_decisions = {"academic_critical", "opportunity", "keep", "noise"}
    clean_decision = decision if decision in valid_decisions else "keep"
    clean_deadlines: list[dict[str, Any]] = []
    for dl in deadlines:
        explicit_tk = dl.get("time_known") if "time_known" in dl else None
        due_at, due_time, time_known = format_due_fields(
            str(dl.get("date", "")), str(dl.get("time", "")), time_known=explicit_tk
        )
        if not due_at:
            continue
        course = (str(dl.get("course") or "")).strip() or None
        d_title = (str(dl.get("title") or "")).strip() or item["title"][:80]
        clean_deadlines.append(
            {
                "title": d_title,
                "course": course,
                "due_at": due_at,
                "due_time": due_time,
                "time_known": time_known,
            }
        )
    return {
        "raw_item_id": int(item["raw_item_id"]),
        "sent_at": item["fetched_at"],
        "raw_text": item["raw_text"],
        "gold_triage": clean_decision,
        "gold_deadlines": clean_deadlines,
    }


_HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Campus Secretary — Local Email Labeler</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --muted: #94a3b8; --text: #f8fafc;
    --border: #334155; --accent: #38bdf8;
    --a: #ef4444; --o: #f59e0b; --k: #22c55e; --n: #64748b;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }
  .wrap { max-width: 920px; margin: 24px auto; padding: 0 16px; }
  .topbar {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 16px; gap: 12px; flex-wrap: wrap;
  }
  .badge {
    background: #0284c7; color: #fff; font-size: 12px; font-weight: 600;
    padding: 4px 10px; border-radius: 999px;
  }
  .progress { color: var(--muted); font-size: 14px; }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px; margin-bottom: 16px;
  }
  .subject { font-size: 18px; font-weight: 700; margin: 0 0 6px; }
  .meta { color: var(--muted); font-size: 13px; margin-bottom: 14px; display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .body-box {
    background: #0b1220; border: 1px solid var(--border); border-radius: 8px;
    padding: 14px; max-height: 360px; overflow-y: auto; white-space: pre-wrap;
    font-size: 14px; color: #e2e8f0;
  }
  .toggle-raw {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    padding: 4px 10px; border-radius: 6px; cursor: pointer; font-size: 12px;
  }
  .toggle-raw:hover { color: var(--text); border-color: var(--accent); }
  .section-title { font-size: 13px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin: 0 0 10px; }
  .dl-row {
    display: grid; grid-template-columns: 150px 120px 130px 1fr auto; gap: 8px;
    margin-bottom: 8px; align-items: center;
  }
  @media (max-width: 720px) { .dl-row { grid-template-columns: 1fr 1fr; } }
  input {
    background: #0b1220; border: 1px solid var(--border); color: var(--text);
    padding: 8px 10px; border-radius: 6px; font-size: 13px; width: 100%;
  }
  .btn {
    border: none; border-radius: 8px; padding: 11px 16px; font-size: 14px;
    font-weight: 600; cursor: pointer; color: #fff; transition: opacity .15s;
  }
  .btn:hover { opacity: 0.9; }
  .btn-a { background: var(--a); }
  .btn-o { background: var(--o); color: #0f172a; }
  .btn-k { background: var(--k); color: #0f172a; }
  .btn-n { background: var(--n); }
  .btn-s { background: transparent; border: 1px solid var(--border); color: var(--muted); }
  .btn-add { background: #334155; color: var(--text); padding: 7px 12px; font-size: 13px; }
  .btn-del { background: #475569; padding: 7px 10px; font-size: 12px; }
  .actions { display: flex; flex-wrap: wrap; gap: 10px; }
  .hint { color: var(--muted); font-size: 12px; margin-top: 10px; }
  .done-box { text-align: center; padding: 48px 20px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div>
      <span class="badge">100% Local (127.0.0.1)</span>
      <span class="progress" id="progress-text" style="margin-left:10px;">Loading...</span>
    </div>
    <button class="toggle-raw" onclick="shutdownServer()">Quit &amp; Close Server</button>
  </div>

  <div id="main-card" class="card">
    <h1 class="subject" id="subject"></h1>
    <div class="meta">
      <span id="meta-info"></span>
      <button class="toggle-raw" id="raw-btn" onclick="toggleRaw()">Show Raw Text</button>
    </div>
    <div class="body-box" id="body-box"></div>
  </div>

  <div id="dl-card" class="card">
    <div class="section-title">Optional: Dated Deadlines / Events in this Email</div>
    <div id="dl-list"></div>
    <button class="btn btn-add" onclick="addDeadlineRow()">+ Add Deadline / Event</button>
  </div>

  <div id="act-card" class="card">
    <div class="section-title">Choose Label (saves immediately &amp; advances)</div>
    <div class="actions">
      <button class="btn btn-a" onclick="submitLabel('academic_critical')">A · Academic Critical</button>
      <button class="btn btn-o" onclick="submitLabel('opportunity')">O · Opportunity</button>
      <button class="btn btn-k" onclick="submitLabel('keep')">K · Keep</button>
      <button class="btn btn-n" onclick="submitLabel('noise')">N · Noise / Promo</button>
      <button class="btn btn-s" onclick="skipItem()">S · Skip</button>
    </div>
    <div class="hint">Shortcuts (when not typing in a box): <b>A</b>, <b>O</b>, <b>K</b>, <b>N</b>, <b>S</b></div>
  </div>

  <div id="done-card" class="card done-box" style="display:none;">
    <h2>All queued emails labeled!</h2>
    <p class="progress" id="done-summary"></p>
    <p>You can close this tab and tell the assistant <b>"done"</b> to run the benchmark.</p>
  </div>
</div>

<script>
let state = { items: [], index: 0, alreadyLabeled: 0, labeledNow: 0, showRaw: false };

async function init() {
  const res = await fetch('/api/items');
  const data = await res.json();
  state.items = data.items;
  state.alreadyLabeled = data.already_labeled;
  render();
}

function render() {
  const total = state.items.length;
  const doneTotal = state.alreadyLabeled + state.labeledNow;
  if (state.index >= total) {
    document.getElementById('main-card').style.display = 'none';
    document.getElementById('dl-card').style.display = 'none';
    document.getElementById('act-card').style.display = 'none';
    document.getElementById('done-card').style.display = 'block';
    document.getElementById('progress-text').textContent = `Total labeled: ${doneTotal}`;
    document.getElementById('done-summary').textContent = `Labeled ${state.labeledNow} in this session (${doneTotal} total in eval/real_gold.jsonl).`;
    return;
  }
  const item = state.items[state.index];
  document.getElementById('progress-text').textContent =
    `Email ${state.index + 1} of ${total} · Total saved: ${doneTotal}`;
  document.getElementById('subject').textContent = item.title;
  document.getElementById('meta-info').textContent = `id=${item.raw_item_id} · fetched=${item.fetched_at}`;
  document.getElementById('body-box').textContent = state.showRaw ? item.raw_text : item.clean_text;
  document.getElementById('raw-btn').textContent = state.showRaw ? 'Show Clean Preview' : 'Show Raw Text';
  document.getElementById('dl-list').innerHTML = '';
  for (const dl of (item.existing_deadlines || [])) {
    addDeadlineRow(dl);
  }
}

function toggleRaw() {
  state.showRaw = !state.showRaw;
  render();
}

function addDeadlineRow(prefill = {}) {
  const row = document.createElement('div');
  row.className = 'dl-row';
  row.innerHTML = `
    <input type="date" class="dl-date" title="Due date">
    <input type="time" class="dl-time" title="Optional clock time">
    <input type="text" class="dl-course" placeholder="Course (e.g. COMP1011)">
    <input type="text" class="dl-title" placeholder="Short task title">
    <button class="btn btn-del" onclick="this.parentElement.remove()">Remove</button>
  `;
  row.querySelector('.dl-date').value = prefill.date || '';
  row.querySelector('.dl-time').value = prefill.time || '';
  row.querySelector('.dl-course').value = prefill.course || '';
  row.querySelector('.dl-title').value = prefill.title || '';
  document.getElementById('dl-list').appendChild(row);
}

function collectDeadlines() {
  const rows = document.querySelectorAll('#dl-list .dl-row');
  const out = [];
  for (const r of rows) {
    const date = r.querySelector('.dl-date').value;
    if (!date) continue;
    out.push({
      date,
      time: r.querySelector('.dl-time').value,
      course: r.querySelector('.dl-course').value,
      title: r.querySelector('.dl-title').value,
    });
  }
  return out;
}

async function submitLabel(decision) {
  if (state.index >= state.items.length) return;
  const item = state.items[state.index];
  const res = await fetch('/api/label', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      raw_item_id: item.raw_item_id,
      decision,
      deadlines: collectDeadlines(),
    }),
  });
  if (res.ok) {
    state.labeledNow += 1;
    state.index += 1;
    render();
  }
}

function skipItem() {
  if (state.index >= state.items.length) return;
  state.index += 1;
  render();
}

async function shutdownServer() {
  await fetch('/api/quit', { method: 'POST' }).catch(() => {});
  document.body.innerHTML = '<div class="wrap"><div class="card done-box"><h2>Server stopped.</h2><p>You can close this tab.</p></div></div>';
}

document.addEventListener('keydown', (e) => {
  if (['INPUT', 'TEXTAREA'].includes(document.activeElement.tagName)) return;
  const k = e.key.toLowerCase();
  if (k === 'a') submitLabel('academic_critical');
  else if (k === 'o') submitLabel('opportunity');
  else if (k === 'k') submitLabel('keep');
  else if (k === 'n') submitLabel('noise');
  else if (k === 's') skipItem();
});

init();
</script>
</body>
</html>
"""


def make_handler(todo_items: list[dict[str, Any]], already_labeled: int, out_path: Path):
    items_by_id = {int(item["raw_item_id"]): item for item in todo_items}
    write_lock = threading.Lock()

    class LabelHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never log email subjects/bodies or noisy HTTP lines to stdout.
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html"):
                body = _HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/items":
                self._send_json(200, {"items": todo_items, "already_labeled": already_labeled})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid json"})
                return

            if self.path == "/api/label":
                rid = int(data.get("raw_item_id", -1))
                item = items_by_id.get(rid)
                if item is None:
                    self._send_json(404, {"error": f"unknown raw_item_id {html.escape(str(rid))}"})
                    return
                record = build_gold_record(
                    item,
                    str(data.get("decision", "keep")),
                    list(data.get("deadlines") or []),
                )
                with write_lock:
                    upsert_gold_record(out_path, record)
                self._send_json(200, {"ok": True, "raw_item_id": rid})
                return

            if self.path == "/api/quit":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            self._send_json(404, {"error": "not found"})

    return LabelHandler


def main() -> None:
    p = argparse.ArgumentParser(description="100% local web UI to label real PolyU emails into eval/real_gold.jsonl")
    p.add_argument("--db", default="data/secretary.db")
    p.add_argument("--out", default="eval/real_gold.jsonl")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--edit-non-noise", action="store_true", help="Review/add deadlines on already-labeled non-noise emails")
    args = p.parse_args()

    out_path = Path(args.out)
    if args.edit_non_noise:
        todo, already_labeled = load_edit_non_noise_items(out_path, args.limit)
    else:
        todo, already_labeled = load_todo_items(Path(args.db), out_path, args.limit)
    if not todo:
        print(f"[label-ui] Nothing left to label ({already_labeled} already in {out_path}).")
        return

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(todo, already_labeled, out_path))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"[label-ui] Serving {len(todo)} unlabeled emails at {url} (100% local, Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("[label-ui] Stopped.")


if __name__ == "__main__":
    main()
