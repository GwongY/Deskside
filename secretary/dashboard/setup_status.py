"""Setup checklist for the Settings view: what works, what the owner still has to do.

Booleans and short fixes only: no secret values, no endpoints, no file paths in the output.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Callable

from secretary.__main__ import _parse_host_port, _tcp_open
from secretary.config import Settings
from secretary.llm import on_demand
from secretary.llm.client import is_local
from secretary.store import repo

MIN_TRIAGE_LABELS = 40
SANDBOX_DETAIL = "Not checked in the public sandbox"


# What the app needs to be useful at all; everything else on the list is an extra.
ESSENTIAL = ("model", "gmail", "school")
FIRST_START_KEY = "first_start_done"


def _check(id_: str, label: str, state: str, detail: str, fix: str = "") -> dict[str, Any]:
    return {"id": id_, "label": label, "state": state, "detail": detail, "fix": fix, "essential": id_ in ESSENTIAL}


def connected(settings: Settings, conn: sqlite3.Connection) -> bool:
    """Is there anything to read deadlines from? Mail, a school site, or messages already stored."""
    if settings.gmail_configured or any(x.enabled for x in repo.list_sites(conn)):
        return True
    return conn.execute("SELECT 1 FROM raw_item r JOIN source s ON s.id = r.source_id WHERE s.kind <> 'decoy' "
                        "LIMIT 1").fetchone() is not None


def first_start(settings: Settings, conn: sqlite3.Connection) -> dict[str, bool]:
    """Should the page open the setup guide by itself? Once, for someone with nothing connected."""
    on = connected(settings, conn)
    return {"show": not on and not repo.get_setting(conn, FIRST_START_KEY), "connected": on}


def setup_status(settings: Settings, conn: sqlite3.Connection, *,
                 tcp_probe: Callable[[str, int], bool] = _tcp_open,
                 sandbox_public: bool = False) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    # model
    if sandbox_public:
        checks.append(_check("model", "Local model", "off", SANDBOX_DETAIL))
    elif not is_local(settings.llm_base_url):
        checks.append(_check("model", "Local model", "warn", "The model address is not on this PC",
                             "Point LLM_BASE_URL at 127.0.0.1"))
    else:
        host, port = _parse_host_port(settings.llm_base_url, 8080)
        up = tcp_probe(host, port)
        if not up and on_demand.available(settings):
            checks.append(_check("model", "Local model", "ok", "Resting. It loads when you chat or when mail waits"))
        else:
            checks.append(_check("model", "Local model", "ok" if up else "warn",
                                 "The model is running" if up else "The model is not running",
                                 "" if up else "Open the setup guide: one button downloads and starts it"))

    # gmail
    gmail_ok = bool(settings.gmail_address.strip() and settings.gmail_app_password.strip())
    try:  # Outlook on the web, read in Agent Chrome, counts as mail set up too
        outlook_ok = any(x.enabled and x.kind == "outlook" for x in repo.list_sites(conn))
    except sqlite3.Error:
        outlook_ok = False
    mail_ok = gmail_ok or outlook_ok
    checks.append(_check("gmail", "Mail", "ok" if mail_ok else "warn",
                         ("Outlook is read in Agent Chrome" if outlook_ok else "Address and app password are set")
                         if mail_ok else "Not set up",
                         "" if mail_ok else "Settings -> Mail account: press Use Outlook"))

    # school: a course site to read
    try:
        course = [x.name for x in repo.list_sites(conn) if x.enabled and x.kind != "outlook"]
    except sqlite3.Error:
        course = []
    checks.append(_check("school", "Course site", "ok" if course else "warn",
                         f"{len(course)} added" if course else "No course site yet",
                         "" if course else "Open the setup guide and choose your university"))

    # lms
    if sandbox_public:
        checks.append(_check("lms", "Blackboard / Canvas browser", "off", SANDBOX_DETAIL))
    else:
        host, port = _parse_host_port(settings.chrome_cdp_url, 9333)
        up = tcp_probe(host, port)
        checks.append(_check("lms", "Blackboard / Canvas browser", "ok" if up else "warn",
                             "Chrome is reachable" if up else "Chrome is not reachable",
                             "" if up else "Settings -> Agent Chrome: press Start Agent Chrome"))

    # email_send
    mode = settings.email_send_mode
    if mode == "off":
        checks.append(_check("email_send", "Send questions by email", "off", "Off",
                             "Settings -> Email sending and notes folder: press Save drafts or Send"))
    else:
        checks.append(_check("email_send", "Send questions by email", "ok",
                             "Drafts only" if mode == "drafts" else "Sends after your approval"))

    # discord
    token = bool(settings.discord_bot_token.strip())
    checks.append(_check("discord", "Discord bot", "ok" if token else "off",
                         "Bot token is set" if token else "No bot token",
                         "" if token else "Paste it in Settings -> Discord bot"))

    # timetable
    has_tt = repo.get_timetable(conn) is not None
    checks.append(_check("timetable", "Timetable", "ok" if has_tt else "warn",
                         "Uploaded" if has_tt else "No timetable yet",
                         "" if has_tt else "Upload your timetable .ics in Schedule"))

    # study_plan
    plan = repo.approved_study_plan(conn)
    stale = repo.stale_study_items(conn)
    if plan is None:
        checks.append(_check("study_plan", "Study plan", "off", "No approved plan",
                             "Ask for a study plan in chat and approve it"))
    elif stale:
        checks.append(_check("study_plan", "Study plan", "warn",
                             f"{len(stale)} item(s) changed since it was planned",
                             "Ask for a new study plan in chat"))
    else:
        checks.append(_check("study_plan", "Study plan", "ok", "Approved and up to date"))

    # triage_labels
    counts = repo.triage_label_counts(conn)
    total = sum(counts.values())
    enough = total >= MIN_TRIAGE_LABELS
    checks.append(_check("triage_labels", "Skipped-mail labels", "ok" if enough else "warn",
                         f"{total} label(s), {counts['wrong_skip']} wrongly skipped",
                         "" if enough else "Review skipped mail in Settings to add labels"))

    # notes: counts only, never a path
    if settings.notes_dir is None:
        checks.append(_check("notes", "Notes and documents", "off", "No notes folder",
                             "Settings -> Email sending and notes folder: set your notes folder (Markdown, text, PDF)"))
    else:
        files = int(conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0])
        chunks = int(conn.execute("SELECT COUNT(*) FROM note_chunk").fetchone()[0])
        checks.append(_check("notes", "Notes and documents", "ok" if files else "warn",
                             f"{files} file(s), {chunks} passage(s) indexed",
                             "" if files else "The folder is indexed when the app starts and on every collect"))

    return {"checks": checks}
