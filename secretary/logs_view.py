"""Logs by chat (T0, read only): "show recent errors", "show the audit log for canvas", "privacy report",
"why didn't the Canvas run work", "show dead letters", "show my requests".

Plain sentences with local times, built by code from the audit log, the model-call log, the request log, the
site table and the privacy report. Never shown: message bodies or titles of held (suspicious) or decoy mail,
the text of the owner's requests (the request log is shown as time, channel and intent only), and secrets
(no audit row holds one). Long output is capped; the reply says how many lines were left out.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from secretary import timeline
from secretary.store import repo

MAX_LINES = 15
SCOPES = ("errors", "audit", "privacy", "site_run", "dead_letters", "requests")
_ERROR_EVENTS_EXTRA = {"session_expired", "cdp_error", "gmail_error", "decoy_error", "site_skipped"}
_SITE_STATUS_WHY = {
    "ok": "it read fine",
    "partial": "it read some parts; others failed",
    "signed_out": "you were signed out. Say \"open sign in for <site>\", sign in yourself in Agent Chrome, then say \"done\"",
    "chrome_closed": "the agent Chrome was not open. Start it and collect again",
    "error": "it hit an error",
    "not_built": "the reader for this kind of site is not built yet",
}
_ONE_LINE = re.compile(r"[\x00-\x1f\x7f]+")


def _local(iso: str, tz: Any) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(tz).strftime("%a %d %b %H:%M")
    except (TypeError, ValueError):
        return "?"


def _clean(text: Any, limit: int = 60) -> str:
    return _ONE_LINE.sub(" ", str(text or "")).strip()[:limit]


def _cap(lines: list[str], head: str, empty: str) -> str:
    if not lines:
        return empty
    more = len(lines) - MAX_LINES
    out = [head, *lines[:MAX_LINES]]
    if more > 0:
        out.append(f"... and {more} more (open What I did in the dashboard for all of them).")
    return "\n".join(out)


def _detail(row: sqlite3.Row) -> dict[str, Any]:
    try:
        d = json.loads(row["detail"] or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _site_names(conn: sqlite3.Connection) -> dict[int, str]:
    return {int(r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM site")}


def errors_text(conn: sqlite3.Connection, tz: Any, *, now: datetime, days: int = 7) -> str:
    since = repo.utc_iso(now.astimezone(timezone.utc) - timedelta(days=days))
    names = _site_names(conn)
    lines: list[tuple[str, str]] = []
    marks = ",".join("?" * len(_ERROR_EVENTS_EXTRA))
    for r in conn.execute("SELECT id, ts, actor, event, detail FROM audit WHERE ts >= ? AND "
                          "(event LIKE '%\\_error' ESCAPE '\\' OR event IN (" + marks + ")) ORDER BY id DESC LIMIT 200",
                          (since, *sorted(_ERROR_EVENTS_EXTRA))):
        d = _detail(r)
        ev = r["event"]
        where = names.get(d.get("site_id")) if isinstance(d.get("site_id"), int) else None
        if ev == "session_expired":
            text = f"signed out of {where or _clean(d.get('source'), 30) or 'a site'}: sign in again in the agent Chrome"
        elif ev == "site_skipped":
            text = f"{where or 'a site'} was skipped ({_clean(d.get('reason'), 40).replace('_', ' ')})"
        else:
            what = ev[: -len("_error")] if ev.endswith("_error") else ev
            text = f"{what.replace('_', ' ')} error ({_clean(d.get('error'), 40) or 'no detail'})"
            if where:
                text += f" on {where}"
        lines.append((r["ts"], text))
    for r in conn.execute("SELECT started, step, error FROM run_log WHERE started >= ? AND error IS NOT NULL "
                          "ORDER BY id DESC LIMIT 50", (since,)):
        lines.append((r["started"], f"model call failed in {_clean(r['step'], 30)} ({_clean(r['error'], 40)})"))
    for r in conn.execute("SELECT ts, detail FROM audit WHERE ts >= ? AND event = 'dead_letter' ORDER BY id DESC "
                          "LIMIT 50", (since,)):
        d = _detail(r)
        rid = d.get("raw_item_id")
        lines.append((r["ts"], "a message could not be read after retries" + (f" (message #{rid})" if isinstance(rid, int) else "")))
    lines.sort(key=lambda x: x[0], reverse=True)
    return _cap([f"{_local(ts, tz)} {t}" for ts, t in lines], f"Problems in the last {days} days (newest first):",
                f"No errors in the last {days} days.")


def _site_filter(conn: sqlite3.Connection, site_hint: str | None) -> tuple[int | None, str | None]:
    if not site_hint:
        return None, None
    from secretary import site_admin

    site = site_admin.find_site(conn, site_hint)
    return (int(site.id), site.name) if site is not None else (-1, site_hint)


# lines that would quote a held (possible phishing) email's subject: fixed words instead
_HELD_TEXT = {"mail_warning": "Agent noted a warning on an email (open What I did in the dashboard to see which)",
              "mail_warning_dismissed": "You said a warned email is fine",
              "mail_warning_kept": "You kept a held message hidden"}
_SITE_EVENTS = ("site_add", "site_enabled", "site_edit", "site_remove", "site_run", "site_skipped",
                "session_expired", "submitted_closed")


def audit_text(conn: sqlite3.Connection, settings: Any, *, now: datetime, site_hint: str | None = None,
               days: int = 7) -> str:
    """The audit log in sentences (the same safe lines as What I did); for one site, its own events."""
    tz = settings.tz
    site_id, site_name = _site_filter(conn, site_hint)
    if site_id == -1:
        from secretary import site_admin

        return site_admin.unknown_site_text(conn, site_name or "")
    if site_id is None:
        events = [e for e in timeline.timeline_events(conn, tz, now=now, days=days) if e.audit_id is not None]
        lines = [f"{e.ts.astimezone(tz):%a %d %b %H:%M} {_HELD_TEXT.get(e.kind) or _ONE_LINE.sub(' ', e.safe)}"
                 for e in events]
        return _cap(lines, f"Audit log, last {days} days (newest first):", f"Nothing in the audit log for {days} days.")
    since = repo.utc_iso(now.astimezone(timezone.utc) - timedelta(days=days))
    lines = []
    for r in conn.execute("SELECT ts, actor, event, detail FROM audit WHERE ts >= ? AND event IN (%s) "
                          "ORDER BY id DESC LIMIT 300" % ",".join("?" * len(_SITE_EVENTS)), (since, *_SITE_EVENTS)):
        d = _detail(r)
        if d.get("site_id") != site_id:
            continue
        ev = r["event"]
        if ev == "site_run":
            text = (f"read: {d.get('status', '?')}, {d.get('requests', 0)} requests, "
                    f"{d.get('pages', 0)} pages, hosts opened: {', '.join(d.get('hosts') or []) or 'none'}")
            if d.get("budget_reached"):
                text += ", page limit reached"
            if d.get("time_limit_hit"):
                text += ", time limit reached"
        elif ev == "site_enabled":
            text = "you turned it " + ("on" if d.get("enabled") else "off")
        elif ev == "site_add":
            text = f"you added it ({_clean(d.get('kind'), 20)}, {_clean(d.get('host'), 80)})"
        elif ev == "site_edit":
            text = f"you changed {', '.join(str(f).replace('_', ' ') for f in d.get('fields') or [])}"
            if d.get("new_hosts"):
                text += f" (new hosts: {', '.join(d['new_hosts'])})"
        elif ev == "session_expired":
            text = "you were signed out"
        elif ev == "submitted_closed":
            text = f"closed {d.get('items', 0)} deadlines you already submitted"
        else:
            text = ev.replace("_", " ")
        lines.append(f"{_local(r['ts'], tz)} {text}")
    return _cap(lines, f"Audit log for {site_name}, last {days} days (newest first):",
                f"Nothing in the audit log for {site_name} in {days} days.")


def site_run_text(conn: sqlite3.Connection, settings: Any, *, site_hint: str | None = None) -> str:
    """'Why didn't the Canvas run work?': the last run of one site (or every site), in words."""
    from secretary import site_admin

    tz = settings.tz
    if site_hint:
        site = site_admin.find_site(conn, site_hint)
        if site is None:
            return site_admin.unknown_site_text(conn, site_hint)
        sites = [site]
    else:
        sites = repo.list_sites(conn)
    if not sites:
        return "No sites yet. Say \"add my <site> https://...\" to add one."
    lines = []
    for s in sites:
        if not s.last_run:
            lines.append(f"{s.name}: not read yet" + ("" if s.enabled else " (it is off)") + ".")
            continue
        st = s.last_stats or {}
        why = _SITE_STATUS_WHY.get(s.last_status or "", s.last_status or "unknown")
        text = f"{s.name}, last run {_local(s.last_run, tz)}: {why}."
        facts = [f"{st.get('requests', 0)} requests", f"{st.get('pages', 0)} pages"]
        if st.get("grades"):
            facts.append(f"{st['grades']} grades")
        text += " " + ", ".join(facts) + f"; hosts opened: {site_admin.hosts_line(st)}."
        fails = st.get("endpoint_failures") or []
        if fails:
            text += " Failed: " + ", ".join(
                f"{_clean(f.get('endpoint'), 30)} ({_clean(f.get('status'), 20)}"
                + (f" x{f['count']}" if f.get("count", 1) > 1 else "") + ")" for f in fails[:5]) + "."
        if st.get("fallbacks"):
            text += f" Used the fallback for: {', '.join(_clean(x, 30) for x in st['fallbacks'][:5])}."
        if st.get("budget_reached"):
            text += f" Stopped at its page limit ({s.page_budget} requests); raise it with \"change the page limit for {s.name} to <n>\"."
        if st.get("time_limit_hit"):
            text += f" Stopped at its time limit ({s.time_limit_s} s)."
        if not s.enabled:
            text += " It is off now."
        lines.append(text)
    return "\n".join(lines)


def dead_letters_text(conn: sqlite3.Connection, tz: Any) -> str:
    rows = repo.recent_dead_letters(conn, limit=30)
    lines = []
    for r in rows:
        d = _detail(r)
        rid = d.get("raw_item_id")
        lines.append(f"{_local(r['ts'], tz)} message" + (f" #{rid}" if isinstance(rid, int) else "")
                     + " could not be read after retries")
    return _cap(lines, "Messages the agent gave up on (newest first):", "No dead letters: every message was read.")


def requests_text(conn: sqlite3.Connection, tz: Any, *, now: datetime, days: int = 1) -> str:
    """Time, channel and intent of the owner's recent requests; never their text."""
    since = repo.utc_iso(now.astimezone(timezone.utc) - timedelta(days=days))
    lines = [f"{_local(r['ts'], tz)} via {r['via'].replace('_', ' ')}: {_clean(r['intent'], 40) or '?'}"
             for r in conn.execute("SELECT ts, via, intent FROM request_log WHERE ts >= ? ORDER BY id DESC LIMIT 200",
                                   (since,))]
    return _cap(lines, "Your recent requests (time, where, what kind; the words are kept on this PC only):",
                "No requests logged today.")


def privacy_text(conn: sqlite3.Connection, settings: Any, *, now: datetime) -> str:
    from secretary import privacy_report

    rep = privacy_report.build_privacy_report(conn, settings, now=now, days=7)
    n = rep["network"]
    lines = [f"Privacy report (last 7 days). {n['headline']}"]
    for c in n["categories"]:
        if c["attempts"]:
            lines.append(f"- {c['title']}: {c['attempts']} connections, {c['blocked']} blocked")
    ob = rep["outbound_blocks"]
    lines.append(f"- Outbound guard blocked {ob['total']} sends.")
    failed = [c for c in rep["static_checks"] if c["status"] == "FAIL"]
    passed = sum(1 for c in rep["static_checks"] if c["status"] == "PASS")
    lines.append(f"- Checks: {passed} passed, {len(failed)} failed" +
                 (": " + "; ".join(c["title"] for c in failed[:5]) if failed else "."))
    for s in rep.get("sites", [])[:10]:
        lines.append(f"- Site {s['name']}: hosts opened {', '.join(s['hosts']) or 'none'}")
    lines.append("Full report: dashboard Settings, Privacy, or `secretary privacy-report`.")
    return "\n".join(lines)


def logs_text(conn: sqlite3.Connection, settings: Any, scope: str, *, now: datetime, site: str | None = None,
              days: int = 7) -> str:
    tz = settings.tz
    if scope == "errors":
        return errors_text(conn, tz, now=now, days=days)
    if scope == "audit":
        return audit_text(conn, settings, now=now, site_hint=site, days=days)
    if scope == "privacy":
        return privacy_text(conn, settings, now=now)
    if scope == "site_run":
        return site_run_text(conn, settings, site_hint=site)
    if scope == "dead_letters":
        return dead_letters_text(conn, tz)
    if scope == "requests":
        return requests_text(conn, tz, now=now, days=max(1, min(days, 7)))
    return "Say \"show recent errors\", \"show the audit log\", \"privacy report\" or \"why didn't Canvas work\"."
