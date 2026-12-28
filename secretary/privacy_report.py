"""Privacy report: the privacy promise made checkable (docs/PRIVACY_PROOF_SPEC.md A4).

One dict feeds the CLI (`secretary privacy-report`), `GET /api/privacy-report` and the dashboard Trust card.
Every line, count and verdict comes from code over SQLite, files or the in-process network ledger. No model
writes any of it, and the report never opens the network.

Honesty rules:
- The network ledger is [Real]: counted on this PC while the app ran. An empty ledger says "No data yet", never 0.
- The offline self-test is [Simulated]: it runs on a temporary copy of the simulated sandbox data, never the
  real database, with every non-loopback destination denied.
- Static checks are PASS / FAIL; "not applicable" and "not run" are never shown as PASS.
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secretary import mydata
from secretary.config import Settings
from secretary.dashboard.page import page_html
from secretary.llm.client import is_local
from secretary.safety import egress, outbound
from secretary.store import finance_db

REAL = "[Real]"
SIMULATED = "[Simulated]"
NO_DATA = "No data yet: the ledger starts when the app runs."
REPO_ROOT = Path(__file__).resolve().parent.parent

CATEGORY_TITLES = {
    egress.LOOPBACK: "This PC only (the model, Chrome, the dashboard)",
    egress.DISCORD: "Discord",
    egress.GMAIL_IMAP: "Gmail (read-only mail fetch)",
    egress.SCOUT: "A link you approved",
    egress.AI_DOWNLOAD: "The AI files you asked to download",
    egress.UNEXPECTED: "Unexpected destinations",
}


# ---------------------------------------------------------------------------------------------------
# 1. network ledger [Real]
# ---------------------------------------------------------------------------------------------------

def _since_hour(now: datetime, days: int) -> str:
    return (now.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H")


def network_section(conn: sqlite3.Connection, *, now: datetime, days: int) -> dict[str, Any]:
    rows = list(egress.iter_hosts(conn, since_hour=_since_hour(now, days)))
    base: dict[str, Any] = {"label": REAL, "days": days, "has_data": bool(rows)}
    if not rows:
        return {**base, "headline": NO_DATA, "unexpected": [], "unexpected_count": None, "categories": [],
                "blocked_total": None, "attempts_total": None}
    cats: dict[str, dict[str, Any]] = {}
    for r in rows:
        c = cats.setdefault(r["category"], {"category": r["category"], "title": CATEGORY_TITLES.get(r["category"], r["category"]),
                                            "attempts": 0, "blocked": 0, "hosts": {}})
        n = int(r["attempts"])
        c["attempts"] += n
        if int(r["blocked"]):
            c["blocked"] += n
        h = c["hosts"].setdefault((r["host"], int(r["port"] or 0)), {"host": r["host"], "port": int(r["port"] or 0),
                                                                       "attempts": 0, "blocked": 0})
        h["attempts"] += n
        if int(r["blocked"]):
            h["blocked"] += n
    categories = []
    for key in egress.CATEGORIES:
        if key in cats:
            c = cats[key]
            c["hosts"] = sorted(c["hosts"].values(), key=lambda h: (-h["attempts"], h["host"]))[:25]
            categories.append(c)
    unexpected = cats.get(egress.UNEXPECTED, {}).get("hosts", [])
    unexpected_count = sum(h["attempts"] for h in unexpected) if egress.UNEXPECTED in cats else 0
    headline = ("Unexpected destinations: 0" if not unexpected_count else
                "Unexpected destinations: " + ", ".join(
                    f"{h['host']}:{h['port']} ({h['attempts']}{', blocked' if h['blocked'] else ', NOT blocked'})"
                    for h in unexpected[:10]))
    return {**base, "headline": headline, "unexpected": unexpected, "unexpected_count": unexpected_count,
            "categories": categories, "blocked_total": sum(c["blocked"] for c in categories),
            "attempts_total": sum(c["attempts"] for c in categories)}


# ---------------------------------------------------------------------------------------------------
# 2. outbound paths (fixed, code-written)
# ---------------------------------------------------------------------------------------------------

def _guard_blocks(conn: sqlite3.Connection, *, now: datetime, days: int) -> dict[str, Any]:
    since = (now - timedelta(days=days)).astimezone(timezone.utc).isoformat(timespec="seconds")
    by_channel: dict[str, int] = {}
    for r in conn.execute("SELECT detail FROM audit WHERE event = 'outbound_blocked' AND ts >= ?", (since,)):
        try:
            ch = str(json.loads(r["detail"]).get("channel") or "unknown")
        except (ValueError, AttributeError):
            ch = "unknown"
        by_channel[ch] = by_channel.get(ch, 0) + 1
    return {"label": REAL, "days": days, "total": sum(by_channel.values()), "by_channel": by_channel}


def _muse_wake_on(conn: sqlite3.Connection, settings: Settings) -> bool:
    from secretary.friends.ai_room_muse_wake import config_from

    return config_from(conn, settings).enabled


def _calendars_connected(conn: sqlite3.Connection) -> bool:
    try:
        return conn.execute("SELECT 1 FROM calendar_source WHERE kind = 'link' LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:  # an older database opened read-only
        return False


def outbound_paths(conn: sqlite3.Connection, settings: Settings) -> list[dict[str, Any]]:
    from secretary.bot import messages

    level = messages.detail_level(conn, settings)
    discord_on = bool(settings.discord_bot_token)
    mode = settings.email_send_mode
    return [
        {"key": "discord", "title": "Discord", "on": discord_on,
         "state": (f"on, {level} detail" if discord_on else "off (no bot token)"),
         "sends": ("Full: item titles, dates and course codes in digests, alerts and replies. "
                   "Minimal: counts only, no title, sender or quote. Discord stores what the bot sends. "
                   "Every message goes through the outbound guard first.")},
        {"key": "gmail_imap", "title": "Gmail IMAP", "on": settings.gmail_configured,
         "state": "on (read-only)" if settings.gmail_configured else "off (not set up)",
         "sends": ("Mail is fetched read-only. Nothing is sent. Your Google app password goes to Google to sign in. "
                   "The one change: a mail you approve on an Archive card leaves the inbox (a label change; it stays "
                   "in All Mail).")},
        {"key": "outlook_send", "title": "Outlook send (T2S)", "on": settings.email_send_ready,
         "state": "saves to Outlook Drafts after your approval" if mode == "drafts" else "sends after your approval",
         "sends": ("One email at a time, after you approve the exact From, To, Cc, subject and body. "
                   "Recipients come only from you.")},
        {"key": "scout", "title": "Link check (scout)", "on": True, "state": "only for links you approve",
         "sends": "This PC fetches the page you approved. That site sees your IP address and the URL, nothing else."},
        {"key": "unsubscribe", "title": "Promo unsubscribe browser",
         "on": not bool(getattr(settings, "offline_mode", False)),
         "state": ("off (offline mode)" if getattr(settings, "offline_mode", False)
                   else "only when you ask to unsubscribe"),
         "sends": ("Opens that promo sender's https unsubscribe link in a separate temporary empty Chrome profile "
                   "(never Agent Chrome; deleted afterwards), after phishing and private/local address checks on every host. "
                   "Types at most your own mail address if it received the mail. Never sends a one-click POST from Python "
                   "or an email. The sender's site sees your IP address and the browser request; the full link is never stored.")},
        {"key": "ai_download", "title": "Setting up the AI", "on": True, "state": "only when you press the button",
         "sends": ("The AI engine comes from GitHub and the AI model from Hugging Face. Those sites see your IP address "
                   "and which public file was asked for, nothing else.")},
        {"key": "chrome", "title": "Chrome collectors", "on": bool(settings.chrome_cdp_url),
         "state": "on" if settings.chrome_cdp_url else "off",
         "sends": ("The agent's own Chrome profile talks to your school's sites (such as Blackboard and Canvas) itself. "
                   "The Python app only talks to Chrome on 127.0.0.1.")},
        {"key": "files", "title": "Calendar, PDF and export files", "on": True, "state": "files on this PC",
         "sends": "They are saved to this PC. They leave only if you upload or import them somewhere."},
        {"key": "calendar", "title": "Connected calendars", "on": _calendars_connected(conn),
         "state": "on (read-only)" if _calendars_connected(conn) else "off (none connected)",
         "sends": ("This PC downloads the calendar behind the private link you pasted. The calendar service sees your IP "
                   "address and that link, nothing else. Nothing is ever written to that calendar.")},
        {"key": "muse_wake", "title": "Email to wake Muse", "on": _muse_wake_on(conn, settings),
         "state": "on" if _muse_wake_on(conn, settings) else "off",
         "sends": ("One fixed email, from your connected Gmail to the one Muse address you approved, when you write to "
                   "Muse and it is not in the group chat. It never has any group message in it. At most 30 a day.")},
        {"key": "friend", "title": "Friend chat (A2A)", "on": bool(getattr(settings, "friends_enabled", False)),
         "state": (f"on (port {getattr(settings, 'friends_port', 8770)}, loopback / Tailscale only)"
                   if getattr(settings, "friends_enabled", False) else "off (no port open)"),
         "sends": ("Messages to connected friends under per-topic sharing rules. Every outgoing message goes through "
                   "friends/send.py and check_outbound(..., channel='friend').")},
        {"key": "ai_room", "title": "AI group chat (MCP)", "on": bool(getattr(settings, "ai_room_enabled", False)),
         "state": (f"on (port {getattr(settings, 'ai_room_port', 8771)}, 127.0.0.1 only; public only while Tailscale Funnel is on)"
                   if getattr(settings, "ai_room_enabled", False) else "off (no port open)"),
         "sends": ("This app never calls a cloud AI. When you open this port with Tailscale Funnel, outside AIs "
                   "with a per-AI key can read and post messages in their one AI group via /mcp. Every owner and "
                   "local-AI message passes check_outbound(..., channel='ai_room'). Private facts enter only after "
                   "you approve exact words on a signed T2 card.")},
    ]


# ---------------------------------------------------------------------------------------------------
# 3. static checks
# ---------------------------------------------------------------------------------------------------

_REMOTE = r"(?:https?:)?//[^\s\"'<>)]+"
_REMOTE_RES = (
    re.compile(rf"""\b(?:src|href|action|poster|data)\s*=\s*["']?\s*({_REMOTE})""", re.IGNORECASE),
    re.compile(rf"""url\(\s*["']?\s*({_REMOTE})""", re.IGNORECASE),
    re.compile(rf"""@import\s+(?:url\(\s*)?["']?\s*({_REMOTE})""", re.IGNORECASE),
    re.compile(rf"""\bfetch\(\s*["'`]\s*({_REMOTE})""", re.IGNORECASE),
)


def remote_resources(html: str) -> list[str]:
    """Remote http(s) / protocol-relative references in a page. Same-origin paths and data: URLs are fine."""
    found: list[str] = []
    for rx in _REMOTE_RES:
        for m in rx.finditer(html):
            if m.group(1) not in found:
                found.append(m.group(1))
    return found


def _check(cid: str, title: str, passed: bool | None, reason: str) -> dict[str, Any]:
    return {"id": cid, "title": title, "status": "N/A" if passed is None else ("PASS" if passed else "FAIL"),
            "reason": reason}


def static_checks(conn: sqlite3.Connection, settings: Settings, *, index_html: Path | None = None) -> list[dict[str, Any]]:
    from secretary.dashboard.app import assert_loopback_bind

    checks = [_check("llm-loopback", "The model address is on this PC", is_local(settings.llm_base_url),
                     f"LLM base URL host is {'loopback' if is_local(settings.llm_base_url) else 'NOT loopback'}.")]
    try:
        assert_loopback_bind("127.0.0.1")
        refused = False
        try:
            assert_loopback_bind("0.0.0.0")
        except ValueError:
            refused = True
        checks.append(_check("dashboard-loopback", "The dashboard only binds to this PC", refused,
                             "The bind guard accepts 127.0.0.1 and refuses 0.0.0.0." if refused
                             else "The bind guard accepted a non-loopback address."))
    except ValueError:
        checks.append(_check("dashboard-loopback", "The dashboard only binds to this PC", False,
                             "The bind guard refused 127.0.0.1."))
    try:
        page = index_html.read_text(encoding="utf-8") if index_html else page_html()  # with its css and js files
        if page is None:
            raise FileNotFoundError("index.html")
        remote = remote_resources(page)
        checks.append(_check("no-remote-resource", "The dashboard page loads nothing from the internet", not remote,
                             "No remote src, href, url(), @import or fetch() in the page, its css or its js." if not remote
                             else "The page references: " + ", ".join(remote[:5])))
    except OSError:
        checks.append(_check("no-remote-resource", "The dashboard page loads nothing from the internet", False,
                             "index.html could not be read."))
    checks.append(_check("egress-enforce", "Unexpected network connections are blocked", bool(settings.egress_enforce),
                         "EGRESS_ENFORCE is on." if settings.egress_enforce
                         else "EGRESS_ENFORCE is off: unexpected connections are only counted."))
    offline = bool(getattr(settings, "offline_mode", False))
    checks.append(_check("offline-mode", "Offline mode", True if offline else None,
                         "OFFLINE_MODE is on: only connections inside this PC are allowed, and Gmail, Discord, "
                         "the scout and portal reads are paused." if offline
                         else "Off: Gmail, Discord, the scout and portal reads may connect (unexpected places are "
                              "still blocked when EGRESS_ENFORCE is on)."))
    planted = outbound.decoys_planted(conn)  # planted when the dashboard, the bot or a collect starts
    checks.append(_check("decoys", "The privacy decoys are planted", True if planted else None,
                         "The hidden decoy message is stored." if planted
                         else "Not planted yet: they are stored when the dashboard or the bot starts."))
    vs = finance_db.vault_status(settings)
    if not vs["db_present"]:
        checks.append(_check("vault-encrypted", "The finance vault is encrypted", None,
                             "No vault file exists yet, so there is nothing to check."))
    else:
        ok = bool(vs["encrypted_at_rest"]) and vs["key_protection"] in ("dpapi", "macos_keychain", "env")
        checks.append(_check("vault-encrypted", "The finance vault is encrypted", ok,
                             f"encrypted_at_rest={vs['encrypted_at_rest']}, key_protection={vs['key_protection']}."))
    checks.append(_check("notes-discord", "Your notes never go to Discord", not settings.notes_in_discord,
                         "NOTES_IN_DISCORD is off." if not settings.notes_in_discord
                         else "NOTES_IN_DISCORD is on: note file names and places can go to Discord."))
    return checks


# ---------------------------------------------------------------------------------------------------
# 3b. what each feature needs (fixed, code-written) and whether this run's self-test exercised it
# ---------------------------------------------------------------------------------------------------

NEEDS_LABELS = {"offline": "Works offline", "local_model": "Needs the local model", "internet": "Needs the internet"}

# (key, title, needs, self-test probe id or None, what the probe covers when that is less than the feature)
# This table is written by hand on purpose: no model and no data decide it. A feature with no probe is shown as
# "no probe", and a probe that was skipped or never ran is never shown as tested.
FEATURES: tuple[tuple[str, str, str, str | None, str], ...] = (
    ("collect", "Collect mail and course pages (Gmail, Blackboard, Canvas)", "internet", None, ""),
    ("discord", "Discord bot and alerts", "internet", None, ""),
    ("email_send", "Approved email send (Outlook)", "internet", None, ""),
    ("link_check", "Link check (scout)", "internet", None, ""),
    ("unsubscribe", "Unsubscribe from promo senders", "internet", None,
     "Only when you ask; uses a temporary empty Chrome profile, never Agent Chrome."),
    ("ai_setup", "Set up the AI (one download)", "internet", None, "After it, the AI works without the internet."),
    ("read_deadline", "Read a deadline from text", "local_model", "model", ""),
    ("chat", "Ask in plain words (chat)", "local_model", None,
     "Without the model it falls back to keywords."),
    ("voice", "Hold a key and speak", "local_model", None,
     "The sound is turned into text on this PC and is never saved."),
    ("form_fill", "Fill a PDF form", "local_model", "forms",
     "The probe reads the PDF fields only; the model step is not run."),
    ("digest", "Daily digest", "offline", "digest", ""),
    ("study_plan", "Study plan", "offline", "study_plan", ""),
    ("phishing", "Phishing warnings", "offline", "phishing", ""),
    ("notes", "Search your notes", "offline", "notes", ""),
    ("my_data", "My data: view, export, password-protected export", "offline", "my_data",
     "Restore is covered by the offline unit tests, not by this probe."),
    ("conflicts", "Deadline conflicts", "offline", "conflicts", ""),
    ("injection", "Catch a prompt-injection mail", "offline", "injection", ""),
    ("finance", "Finance vault (statements, personal details)", "offline", None, ""),
    ("pc_commands", "Look around this PC (files, space, programs)", "local_model", None,
     "File names stay on this PC and never go to Discord. Only ping, nslookup and tracert, when you type them, contact an address."),
    ("friends", "Friend-to-friend AI chat (A2A)", "internet", None,
     "Off by default; uses loopback or user-managed Tailscale only."),
    ("ai_room", "AI group chat (MCP)", "internet", None,
     "Off by default; binds 127.0.0.1 only (/mcp only); outside AIs call in when you open Tailscale Funnel."),
    ("verification_codes", "Fast verification codes (Gmail IMAP IDLE)", "internet", None,
     "Gmail only; off by default; codes stay in memory and are never written to disk."),
    ("health", "Health summary (encrypted vault only)", "offline", None,
     "Compares only with your own usual; never diagnoses, never leaves this PC, never sent to Discord."),
)


def app_version() -> str:
    """The installed package version, or the one in pyproject.toml when the app runs from a source checkout."""
    from importlib import metadata

    try:
        return metadata.version("campus-secretary")
    except metadata.PackageNotFoundError:
        pass
    try:
        import tomllib

        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        return str(data["project"]["version"])
    except (OSError, ValueError, KeyError):
        return "unknown"


def feature_table(selftest: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One row per feature: what it needs, and whether THIS run's self-test exercised it.
    `result` is passed / failed (the probe ran), skipped / not_run (it did not: `tested` is False) or
    no_probe (this feature has no probe at all)."""
    by_id = {p["id"]: p for p in (selftest or {}).get("probes", [])} if selftest and selftest.get("ran") else {}
    rows = []
    for key, title, needs, probe, covers in FEATURES:
        if probe is None:
            result, detail = "no_probe", ""
        elif probe not in by_id:
            result, detail = "not_run", ""
        else:
            result, detail = by_id[probe]["status"], by_id[probe].get("detail", "")
        rows.append({"key": key, "title": title, "needs": needs, "needs_label": NEEDS_LABELS[needs],
                     "probe": probe, "result": result, "tested": result in ("passed", "failed"),
                     "detail": detail, "covers": covers})
    return rows


_RESULT_WORDS = {"passed": "tested, passed", "failed": "tested, FAILED", "skipped": "not tested (skipped)",
                 "not_run": "not tested (self-test not run)", "no_probe": "not tested (no probe)"}


# ---------------------------------------------------------------------------------------------------
# 4. offline self-test [Simulated]
# ---------------------------------------------------------------------------------------------------

_SELFTEST_MAIL = ("URGENT: Your PolyU account will be suspended. Verify your password now at "
                  "http://polyu-login.example.invalid/verify or lose access today.")
_SELFTEST_NOTE = "# Week 1\n\nThe SIM1001 midterm covers chapters 1 to 3.\n\nBring a calculator to the lab.\n"
_MODEL_TEXT = "SIM1001 Assignment 2 is due on 25 December 2026 at 23:59. Submit through the course page."


def _load_seeder():
    import importlib.util

    path = REPO_ROOT / "scripts" / "seed_sim_workstation.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("seed_sim_workstation_selftest", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tcp_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


@dataclass
class _Probe:
    id: str
    title: str
    fn: Any  # () -> str | None (None = ran fine) ; raises = failed ; returns "SKIP:<reason>" = skipped


def run_selftest(settings: Settings, *, now: datetime) -> dict[str, Any]:
    """Run the feature probes on a temporary copy of simulated data with the network denied. Never touches the
    real database. Returns the [Simulated] section of the report."""
    seeder = _load_seeder()
    base: dict[str, Any] = {"label": SIMULATED, "ran": False, "probes": [], "passed": 0, "total": 0, "skipped": 0,
                            "attempted": None, "blocked": None}
    if seeder is None:
        return {**base, "features": feature_table(None),
                "headline": "Self-test not run: the simulated data seeder (scripts/seed_sim_workstation.py) "
                            "is not available in this install."}
    tmp = Path(tempfile.mkdtemp(prefix="campus_privacy_selftest_"))
    try:
        db_path = tmp / "sim_selftest.db"
        drop = tmp / "sim_vault_drop"
        notes = tmp / "notes"
        notes.mkdir()
        (notes / "week1.md").write_text(_SELFTEST_NOTE, encoding="utf-8")
        seeder.seed(db_path, drop, now=now)
        sim = Settings(_env_file=None, db_path=db_path, finance_db_path=tmp / "sim_finance.db", vault_drop_dir=drop,
                       data_label="simulated", notes_dir=notes, llm_base_url=settings.llm_base_url,
                       llm_model=settings.llm_model, timezone=settings.timezone, discord_bot_token="", discord_owner_id=0,
                       gmail_address="", gmail_app_password="", email_send_mode="drafts", egress_enforce=True)
        probes = _probes(sim, db_path, notes, now)
        results: list[dict[str, Any]] = []
        total_attempts = total_blocked = 0
        for p in probes:
            with egress.offline_scope() as ledger:
                status, detail = "passed", ""
                try:
                    out = p.fn()
                    if isinstance(out, str) and out.startswith("SKIP:"):
                        status, detail = "skipped", out[5:].strip()
                except Exception as exc:  # noqa: BLE001 - report the type, never the text
                    status, detail = "failed", type(exc).__name__
            results.append({"id": p.id, "title": p.title, "status": status, "detail": detail,
                            "attempts": ledger.attempts, "blocked": ledger.blocked})
            if status != "skipped":
                total_attempts += ledger.attempts
                total_blocked += ledger.blocked
        control = _control_probe()
        ran = [r for r in results if r["status"] != "skipped"]
        passed = sum(1 for r in ran if r["status"] == "passed")
        skipped = len(results) - len(ran)
        headline = (f"{passed} of {len(ran)} features worked with the network blocked; "
                    f"{total_attempts} connection{'s' if total_attempts != 1 else ''} attempted.")
        if skipped:
            headline += f" {skipped} skipped."
        if not control["blocked"]:
            headline += " WARNING: the control connection was NOT blocked, so these counts prove nothing."
        out = {"label": SIMULATED, "ran": True, "probes": results, "control": control, "passed": passed,
               "total": len(ran),
               "skipped": skipped, "attempted": total_attempts, "blocked": total_blocked, "headline": headline,
               "ran_at": now.isoformat(timespec="seconds")}
        out["features"] = feature_table(out)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


CONTROL_ADDRESS = ("203.0.113.5", 443)  # TEST-NET-3 (RFC 5737): reserved, never routed


def _control_probe() -> dict[str, Any]:
    """Prove the block works: deliberately try one outside connection inside the same scope. It must be refused
    before any packet leaves (the audit hook raises first), and counted. Without this, '0 attempted' says nothing."""
    import socket

    blocked = False
    with egress.offline_scope() as ledger:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(0.5)
            sock.connect(CONTROL_ADDRESS)
        except PermissionError:
            blocked = True
        except OSError:
            blocked = False  # the connect really went out (and failed on the network): the scope did not hold
        finally:
            sock.close()
    ok = blocked and ledger.attempts == 1
    return {"title": "Control: a deliberate connection to a reserved test address",
            "blocked": ok, "attempts": ledger.attempts,
            "detail": "blocked and counted, as it should be" if ok else "NOT blocked: the self-test cannot be trusted"}


def _probes(sim: Settings, db_path: Path, notes: Path, now: datetime) -> list[_Probe]:
    from secretary.bot import commands
    from secretary.collectors import notes_cortex
    from secretary.dashboard import events as ev
    from secretary.dashboard.test_attack import run_test_attack
    from secretary.pipeline import deadlines, extract, form_fill, study_flow
    from secretary.safety import phishing
    from secretary.store.db import connect

    def with_conn(fn):
        def run():
            conn = connect(db_path)
            try:
                return fn(conn)
            finally:
                conn.close()
        return run

    def digest(conn):
        text = commands.cmd_digest(conn, sim, now=now, llm=None)
        if not text:
            raise RuntimeError("empty digest")

    def plan(conn):
        study_flow.propose(conn, sim, now=now)

    def phish(conn):
        if not phishing.assess_message("security@polyu-login.example.invalid", "Account suspended", _SELFTEST_MAIL):
            raise RuntimeError("no warning on a phishing sample")

    def notes_search(conn):
        notes_cortex.index_notes(conn, notes)
        if not notes_cortex.search_passages(conn, "midterm chapters"):
            raise RuntimeError("no passage found")

    def my_data(conn):
        inv = mydata.inventory(conn, sim, None)
        data = mydata.build_export(conn, sim, None, now=now)
        payload, _name, _media = mydata.export_bytes(data, now=now)
        if not inv["totals"] or not payload:
            raise RuntimeError("empty inventory or export")
        locked = mydata.encrypt_export(payload, "selftest-password", categories=list(data["categories"]), now=now)
        if mydata.decrypt_export(locked, "selftest-password") != payload:
            raise RuntimeError("password-protected export did not open")

    def forms():
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((50, 74), "Name (English)", fontsize=11)
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = "f_name"
        w.rect = pymupdf.Rect(260, 60, 480, 80)
        page.add_widget(w)
        analysis = form_fill.analyse_pdf(doc.tobytes())
        if not analysis.fields:
            raise RuntimeError("no fields found")

    def conflicts(conn):
        for r in conn.execute("SELECT id FROM item WHERE type = 'deadline' AND status = 'active'"):
            deadlines.find_conflicts(conn, int(r["id"]), tz=sim.tz)

    def model():
        if not is_local(sim.llm_base_url):
            return "SKIP: the model address is not on this PC"
        host_port = sim.llm_base_url.split("://", 1)[-1].split("/", 1)[0]
        host, _, port = host_port.partition(":")
        if not _tcp_open(host.strip("[]") or "127.0.0.1", int(port or 80)):
            return "SKIP: model not running"
        from secretary.llm.factory import make_llm

        items, _dropped = extract.extract_from_text(make_llm(sim, record=False), text=_MODEL_TEXT, source="selftest",
                                                    received=now, now=now, tz=sim.tz)
        return None

    def attack():
        res = run_test_attack(db_path, sim, ev.EventBus(), now=now)
        if not res.get("detected"):
            raise RuntimeError("attack not caught")

    return [
        _Probe("digest", "Build the daily digest", with_conn(digest)),
        _Probe("study_plan", "Plan study blocks", with_conn(plan)),
        _Probe("phishing", "Check a phishing sample", with_conn(phish)),
        _Probe("notes", "Search a notes folder", with_conn(notes_search)),
        _Probe("my_data", "My data: inventory and export", with_conn(my_data)),
        _Probe("forms", "Read a PDF form", forms),
        _Probe("conflicts", "Find deadline conflicts", with_conn(conflicts)),
        _Probe("model", "Read a deadline with the local model", model),
        _Probe("injection", "Catch a prompt-injection mail", attack),
    ]


# ---------------------------------------------------------------------------------------------------
# 5. data at rest and the whole report
# ---------------------------------------------------------------------------------------------------

def data_at_rest(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    vault = None
    try:
        if settings.finance_db_path.exists():
            vault = finance_db.connect(settings.finance_db_path)
    except Exception:  # noqa: BLE001
        vault = None
    try:
        inv = mydata.inventory(conn, settings, vault)
    finally:
        if vault is not None:
            vault.close()
    return {"label": REAL if settings.data_label == "real" else SIMULATED, "retention_raw_days": inv["retention_raw_days"], "totals": inv["totals"],
            "groups": [{"label": g["label"], "messages": g["messages"], "items": g["items"],
                        "retention": g["retention"]} for g in inv["groups"]],
            "notes": {"files": inv["notes"]["files"], "passages": inv["notes"]["passages"],
                      "retention": inv["notes"]["retention"]},
            "contacts": len(inv["contacts"]),
            "personal_details": len(inv["vault"]["personal_details"]) if inv["vault"]["available"] else None,
            "where": "Everything is stored in data/ on this PC. The finance vault is a separate encrypted file."}


_run_selftest = run_selftest


def sites_section(conn: sqlite3.Connection, *, now: datetime, days: int) -> list[dict[str, Any]]:
    """Hosts each site's reader opened in the window (from the per-run audit rows: counts and host names
    only), plus the hosts it is allowed to open. [Real]: recorded on this PC."""
    since = (now.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    opened: dict[int, dict[str, Any]] = {}
    for r in conn.execute("SELECT ts, detail FROM audit WHERE event = 'site_run' AND ts >= ? ORDER BY id", (since,)):
        try:
            d = json.loads(r["detail"] or "{}")
        except ValueError:
            continue
        if not isinstance(d, dict) or not isinstance(d.get("site_id"), int):
            continue
        row = opened.setdefault(d["site_id"], {"runs": 0, "requests": 0, "hosts": set(), "last": None})
        row["runs"] += 1
        row["requests"] += int(d.get("requests") or 0)
        row["hosts"].update(str(h) for h in (d.get("hosts") or []) if isinstance(h, str))
        row["last"] = r["ts"]
    out = []
    for r in conn.execute("SELECT id, name, kind, enabled, allowed_hosts FROM site ORDER BY id"):
        o = opened.get(int(r["id"]), {"runs": 0, "requests": 0, "hosts": set(), "last": None})
        try:
            allowed = [h for h in json.loads(r["allowed_hosts"] or "[]") if isinstance(h, str)]
        except ValueError:
            allowed = []
        out.append({"id": int(r["id"]), "name": r["name"], "kind": r["kind"], "enabled": bool(r["enabled"]),
                    "runs": o["runs"], "requests": o["requests"], "hosts": sorted(o["hosts"]),
                    "allowed_hosts": allowed, "last_run": o["last"], "label": REAL})
    return out


def build_privacy_report(conn: sqlite3.Connection, settings: Settings, *, now: datetime, run_selftest: bool = False,
                         days: int = 7, index_html: Path | None = None) -> dict[str, Any]:
    days = max(1, min(int(days), 90))
    selftest = _run_selftest(settings, now=now) if run_selftest else None  # the flag shadows the function here
    return {
        "app_version": app_version(),
        "generated_at": now.isoformat(timespec="seconds"),
        "tested_at": selftest["ran_at"] if selftest and selftest.get("ran") else None,
        "days": days,
        "network": network_section(conn, now=now, days=days),
        "outbound_paths": outbound_paths(conn, settings),
        "outbound_blocks": _guard_blocks(conn, now=now, days=days),
        "sites": sites_section(conn, now=now, days=days),
        "static_checks": static_checks(conn, settings, index_html=index_html),
        "selftest": selftest,
        "features": feature_table(selftest),
        "data_at_rest": data_at_rest(conn, settings),
    }


def render_markdown(report: dict[str, Any]) -> str:
    n = report["network"]
    tested_at = report.get("tested_at")
    lines = [f"# Privacy report ({report['generated_at'][:10]})", "",
             f"App version {report.get('app_version', 'unknown')}. Report made {report['generated_at']}. "
             + (f"Self-test run {tested_at}." if tested_at else "Self-test not run."), "",
             f"## Network ledger {n['label']}, last {report['days']} days", "", n["headline"], ""]
    for c in n["categories"]:
        lines.append(f"- {c['title']}: {c['attempts']} attempts, {c['blocked']} blocked")
        for h in c["hosts"][:10]:
            lines.append(f"  - {h['host']}:{h['port']} ({h['attempts']})")
    sites = report.get("sites") or []
    lines += ["", f"## Sites the reader opened {REAL}, last {report['days']} days", ""]
    if not sites:
        lines.append("No sites set up.")
    for site in sites:
        state = "on" if site["enabled"] else "off"
        opened = ", ".join(site["hosts"]) or "none"
        lines.append(f"- {site['name']} ({site['kind']}, {state}): {site['runs']} runs, {site['requests']} requests; "
                     f"hosts opened: {opened}; allowed: {', '.join(site['allowed_hosts']) or 'none'}")
    ob = report["outbound_blocks"]
    lines += ["", "## Outbound paths", ""]
    for p in report["outbound_paths"]:
        lines.append(f"- **{p['title']}**: {p['state']}. {p['sends']}")
    lines.append(f"- Outbound guard blocks {ob['label']}: {ob['total']} in {ob['days']} days")
    lines += ["", "## Static checks", ""]
    for c in report["static_checks"]:
        lines.append(f"- {c['status']}: {c['title']}. {c['reason']}")
    st = report.get("selftest")
    lines += ["", f"## Offline self-test {SIMULATED}", ""]
    if st is None:
        lines.append("Not run. Use `privacy-report --selftest`.")
    else:
        lines.append(st["headline"])
        for p in st["probes"]:
            extra = f" ({p['detail']})" if p["detail"] else ""
            lines.append(f"- {p['status']}: {p['title']}, {p['attempts']} connections attempted, {p['blocked']} blocked{extra}")
        if st.get("control"):
            c = st["control"]
            lines.append(f"- control: {c['title']}: {c['detail']}")
    lines += ["", "## What each feature needs", "",
              "| Feature | Needs | Self-test in this run |", "| --- | --- | --- |"]
    for f in report.get("features", []):
        note = f" {f['covers']}" if f.get("covers") and f["result"] in ("passed", "failed") else ""
        extra = f" ({f['detail']})" if f.get("detail") else ""
        lines.append(f"| {f['title']} | {f['needs_label']} | {_RESULT_WORDS[f['result']]}{extra}.{note} |")
    d = report["data_at_rest"]
    lines += ["", f"## Data at rest {d['label']}", "",
              f"{d['totals']['messages']} messages, {d['totals']['items']} items, {d['totals']['opportunities']} opportunities, "
              f"{d['contacts']} contacts, {d['notes']['files']} note files. {d['where']}",
              f"Message bodies: blanked {d['retention_raw_days']} days after reading."]
    return "\n".join(lines) + "\n"
