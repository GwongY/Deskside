"""Security page for university IT (docs/LOYAL_UPGRADES_SPEC.md A2).

One page an IT officer can read in five minutes: what the app connects to, which ports it opens, what it stores
and where, what it can never do, how a student wipes it, and how to check all of this. Built from the running
configuration and the privacy report's own sections, so it can't go stale.

No personal data: counts, category names and host names of services only. No email address, name, mail subject,
file path from the PC or site address the student typed beyond the service host.
"""
from __future__ import annotations

import html
import re
import sqlite3
from datetime import datetime
from typing import Any

from secretary import privacy_report
from secretary.config import Settings

NEVER = (
    "Pay, transfer money or approve a payment.",
    "Make the final submission of a form, assignment or application. A smaller step on a page that changes something "
    "(such as Save or Register) waits for the student's approval of that exact button.",
    "Read, type or store a school password. The student signs in to the agent's own Chrome profile; when Chrome has "
    "already filled in a sign-in page, the agent may press Sign in (the student can switch this off).",
    "Delete anything on a university system.",
    "Unsubscribe on its own: leaving a promo mailing list happens only when the student directly asks (chat, Discord, "
    "or the promo card button), in a separate temporary empty Chrome profile deleted afterwards (never Agent Chrome). "
    "It checks every host against phishing and private/local address rules, types at most the student's own receiving "
    "mail address, never sends an email or one-click POST from Python, and never stores or logs the full link.",
    "Send email on its own: each email needs the student's approval of the exact text and recipients, "
    "and by default it is only saved as a draft.",
)
WIPE = (
    "Dashboard, Settings, My data, Delete everything (asks for the typed word DELETE), or delete the `data/` "
    "folder in the install directory.",
    "Close the agent's Chrome profile and delete its folder to remove the portal sessions.",
)
MODELS = (
    ("Nanbeige 4.3 3B", "Apache 2.0"),
)


_HOST_PORT_RE = re.compile(r"^[a-z][a-z0-9+.-]*://([^/:?#]+)(?::(\d+))?", re.IGNORECASE)


def _port(url: str) -> str:
    """"http://127.0.0.1:8080/v1" -> "127.0.0.1:8080" (string parsing only)."""
    m = _HOST_PORT_RE.match((url or "").strip())
    if not m:
        return ""
    return f"{m.group(1)}:{m.group(2)}" if m.group(2) else m.group(1)


def build_it_sheet(conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = 30) -> dict[str, Any]:
    report = privacy_report.build_privacy_report(conn, settings, now=now, run_selftest=False, days=days)
    net = report["network"]
    rest = report["data_at_rest"]
    ports = [
        ("Dashboard and chat", "127.0.0.1:8765 (refuses any other bind address)"),
        ("Local model server", _port(settings.llm_base_url) + " (refuses a non-local address)"),
        ("Agent Chrome control port", _port(settings.chrome_cdp_url)),
    ]
    stores = [
        ("Mail, portal pages, items and audit log", "SQLite in data/ on this PC",
         f"message bodies blanked after {rest['retention_raw_days']} days"),
        ("Finance vault and personal details", "separate SQLCipher file, key sealed with Windows DPAPI",
         "until the student deletes it"),
        ("Discord token and Gmail app password, if the student saves them", "a file in data/, sealed with Windows DPAPI",
         "until the student removes them"),
        ("Network ledger", "SQLite, counts and host names only", "90 days"),
        ("Portal sign-in cookies", "the agent's own Chrome profile (Chrome's own encryption)", "Chrome's own rules"),
        ("Unsubscribe temporary browser profile", "fresh empty temp folder (no sign-ins or cookies)",
         "deleted immediately after each run; audit keeps sender, host, result and time only (never the full link)"),
    ]
    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "app_version": report["app_version"],
        "offline_mode": bool(getattr(settings, "offline_mode", False)),
        "egress_enforce": bool(settings.egress_enforce),
        "network": {"days": net["days"], "headline": net["headline"],
                    "categories": [{"title": c["title"], "attempts": c["attempts"], "blocked": c["blocked"],
                                    "hosts": [h["host"] for h in c["hosts"][:8]]} for c in net["categories"]]},
        "outbound_paths": [{"title": p["title"], "state": p["state"], "sends": p["sends"]}
                           for p in report["outbound_paths"]],
        "ports": ports,
        "stores": stores,
        "totals": rest["totals"],
        "never": list(NEVER),
        "wipe": list(WIPE),
        "models": list(MODELS),
        "checks": [{"title": c["title"], "status": c["status"]} for c in report["static_checks"]],
        "verify": ["python -m secretary privacy-report --selftest",
                   "python eval/redteam_300.py", "python eval/audit_report.py"],
    }


def render_markdown(sheet: dict[str, Any]) -> str:
    on_off = "on" if sheet["offline_mode"] else "off"
    lines = [
        "# Campus Secretary: security notes for university IT",
        "",
        f"Generated {sheet['generated_at']} from the running app (version {sheet['app_version']}). "
        "The assistant runs on the student's own Windows PC. It reads the student's mail and course pages with "
        "the student's own access and a local AI model. Nothing is sent to a cloud AI service.",
        "",
        f"Offline mode is {on_off}. Blocking of unexpected connections is "
        f"{'on' if sheet['egress_enforce'] else 'off'}.",
        "",
        "## What it connects to",
        "",
        f"Last {sheet['network']['days']} days: {sheet['network']['headline'].rstrip('.')}.",
        "",
    ]
    if sheet["network"]["categories"]:
        lines += ["| Destination | Connections | Blocked | Hosts |", "| --- | --- | --- | --- |"]
        for c in sheet["network"]["categories"]:
            lines.append(f"| {c['title']} | {c['attempts']} | {c['blocked']} | {', '.join(c['hosts']) or '-'} |")
    lines += ["", "| Path | State | What it sends |", "| --- | --- | --- |"]
    lines += [f"| {p['title']} | {p['state']} | {p['sends']} |" for p in sheet["outbound_paths"]]
    lines += ["", "## Ports it opens (this PC only)", "", "| Service | Address |", "| --- | --- |"]
    lines += [f"| {name} | {addr} |" for name, addr in sheet["ports"]]
    lines += ["", "## What it stores", "", "| Data | Where | Kept |", "| --- | --- | --- |"]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in sheet["stores"]]
    lines += ["", "## What it can never do", ""] + [f"- {x}" for x in sheet["never"]]
    lines += ["", "No setting turns these on: the check is in the code, before every step, and approval does not lift it.", "", "## How a student removes it", ""]
    lines += [f"- {x}" for x in sheet["wipe"]]
    lines += ["", "## Models", "", "| Model | Licence |", "| --- | --- |"]
    lines += [f"| {m} | {lic} |" for m, lic in sheet["models"]]
    lines += ["", "## Built-in checks", "", "| Check | Result |", "| --- | --- |"]
    lines += [f"| {c['title']} | {c['status']} |" for c in sheet["checks"]]
    lines += ["", "## How to verify", "", "```"] + sheet["verify"] + ["```", ""]
    return "\n".join(lines)


def render_html(sheet: dict[str, Any]) -> str:
    """A plain printable page: the Markdown, escaped, in a <pre>. No scripts, no remote resources."""
    body = html.escape(render_markdown(sheet))
    return ("<!doctype html><meta charset=\"utf-8\"><title>Campus Secretary: notes for university IT</title>"
            "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 1em}"
            "pre{white-space:pre-wrap}</style><pre>" + body + "</pre>")
