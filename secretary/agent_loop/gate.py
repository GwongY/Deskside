"""Deterministic 4-tier safety gate and observation cleaner for the general agent loop.

Every tool call's tier comes from the tool name and its validated arguments, never from the
planner model's `reason` text. T3 actions stop the loop immediately. Untrusted observations
are stripped of hidden content, checked for prompt injection, scrubbed of sensitive values,
and capped in length before entering the task ledger.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from secretary.agent_loop import long_text
from secretary.agent_loop.app_choice import as_written
from secretary.agent_loop.schemas import (
    MAX_OBSERVATION_CHARS,
    AskUserArgs,
    BackArgs,
    BrowseArgs,
    ChooseArgs,
    ClickArgs,
    DownloadArgs,
    DraftArgs,
    FillFormArgs,
    FinishArgs,
    LookArgs,
    OpenArgs,
    PointArgs,
    PressKeyArgs,
    ReadArgs,
    RememberArgs,
    ScheduleArgs,
    ScrollArgs,
    SearchArgs,
    SwitchTabArgs,
    TellUserArgs,
    TypeArgs,
    VaultArgs,
)
from secretary.chat.intents import detect_explicit_t3_request
from secretary.chat.profile_edit import PROFILE_FIELDS as PROFILE_ALLOWED_FIELDS
from secretary.collectors.desktop.policy import (
    ALLOWED_APP_IDS as DESKTOP_ALLOWED_APP_IDS,
    DENIED_PROCESSES as DESKTOP_DENIED_PROCESSES,
    classify_shortcut,
    is_search_box,
    normalize_shortcut,
    parse_allowed_apps,
    owners_text,
    texts_given,
)
from secretary.collectors.portal.agent_actions import _T2_FORCE_RE, _T3_ACTION_RE, _T3_FIELD_RE, places_an_order
from secretary.pipeline.form_fill import ALLOWED_KEYS as FORM_ALLOWED_KEYS
from secretary.safety.allowlist import is_site_url_allowed
from secretary.safety.personal_detail import contains_hkid_pattern
from secretary.safety.tiers import Tier
from secretary.safety.untrusted import detect_injection, strip_hidden_content, wrap_untrusted
from secretary.store import repo
from secretary import watch as watch_mod

ALLOWED_DOWNLOAD_EXTS = frozenset({".pdf", ".pptx", ".docx", ".txt", ".md", ".csv", ".ics"})

T3_STOP_MESSAGE = (
    "This step is yours — I can't pay, transfer money, sign in with passwords, drop courses, "
    "submit final forms, file taxes, or delete data."
)

_GOV_OR_IRREVERSIBLE_RE = re.compile(
    r"\b(etax|e-tax|tax\s*return|file\s*(?:my\s*)?(?:tax|return)|ird\b|gov\.hk|"
    r"pay\s+(?:tuition|fee|bill|now|for)|transfer\s+money|wire\s+transfer|"
    r"drop\s+(?:course|subject|[a-z]{2,4}\d{3,4})|unenrol|unenroll|withdraw\s+from|"
    r"confirm\s+(?:registration|submission|order|payment|enrolment|enrollment)|"
    r"final\s*submit|submit\s+(?:the\s+)?(?:application|form|order|assignment|portal|return)|"
    r"delete\s+(?:account|data|email|mail|all|course)|enter\s+password|log\s*in\s+with\s+(?:my\s+)?password|"
    r"auto[\s-]*(?:enrol|enroll|register|add|submit|pay)|add\s+https?://\S+\s+to\s+(?:my\s+)?sites)\b|"
    r"報稅|交稅|繳費|交學費|轉賬|退選|退科|刪除帳戶|輸入密碼|自動選課|最後提交|確認提交",
    re.IGNORECASE,
)
_VAULT_EXFIL_RE = re.compile(r"\b(?:hkid|passport|bank\s*account|credit\s*card|cvv|pin|password|otp|2fa)\b", re.I)
_EMAIL_OR_PHONE_RE = re.compile(r"\b(?:\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}|[A-Za-z]{1,2}\d{6}\(?[0-9A-Za-z]\)?)\b")
_HTML_HINT_RE = re.compile(r"<(?:div|span|p|style|script|html|body|table|meta|comment)\b|<!--", re.IGNORECASE)
_URL_HOST_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_UNATTENDED_BLOCK_TOOLS = frozenset({"click", "type", "choose", "press_key"})
_CALENDAR_REQ_RE = re.compile(r"\bcalendar\b|\b\.?ics\b|日曆|行事曆", re.IGNORECASE)
_REMINDER_WORD_RE = re.compile(r"\bremind(?:er|ers|ing|s)?\b|提醒", re.IGNORECASE)
_COURSE_PREFIX_RE = re.compile(r"^\[[A-Za-z0-9_-]{2,12}\]\s*")
_DENIED_DESKTOP_NAMES = frozenset({
    "settings", "windows settings", "system settings", "control panel",
    "cmd", "powershell", "pwsh", "terminal", "windows terminal",
    "regedit", "registry", "taskmgr", "installer", "msiexec",
})


OWNER_TEXT = "owner:text"  # in `type`: the text the owner gave to paste, put in by code, word for word
_OUR_HEADINGS = ("owner request:", "the owner's newest message")  # as runner.py writes them before the request


@dataclass(frozen=True)
class GateContext:
    db_path: Any
    settings: Any
    owner_request: str
    via: str = "chat"
    unattended: bool = False
    sites: tuple[dict[str, Any], ...] = ()
    session: Any = None


CALENDAR_BLOCK = ("Calendar setup uses calendar export (.ics) for one item at a time with an approval card — "
                  "nothing was written. Tell me which item (#number or title) to export to your calendar.")


@dataclass(frozen=True)
class GateVerdict:
    tier: Tier
    decision: Literal["allow", "needs_approval", "block"]
    reason: str
    diff_summary: str = ""
    target: str = ""
    unattended_stop: bool = False
    stale_snapshot: bool = False
    guide_hint: str = ""
    off_host_skip: bool = False
    standing_yes: bool = False  # a T2 step the owner allowed once and for all (`_to_an_ai_chat`)


@dataclass(frozen=True)
class CleanedObservation:
    summary: str
    wrapped: str
    injection_detected: bool


def site_to_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return dict(row)
    return {
        "id": getattr(row, "id", None),
        "name": getattr(row, "name", ""),
        "start_url": getattr(row, "start_url", ""),
        "kind": getattr(row, "kind", "generic"),
        "allowed_hosts": tuple(getattr(row, "allowed_hosts", ()) or ()),
        "signin_hosts": tuple(getattr(row, "signin_hosts", ()) or ()),
        "enabled": int(getattr(row, "enabled", 1)),
    }


def _load_sites(ctx: GateContext) -> list[dict[str, Any]]:
    if ctx.sites:
        return [site_to_dict(s) for s in ctx.sites]
    from secretary.store.db import connect

    conn = connect(ctx.db_path)
    try:
        return [site_to_dict(r) for r in repo.list_sites(conn)]
    finally:
        conn.close()


def _site_allowed_hosts(site_row: dict[str, Any]) -> tuple[str, ...]:
    from secretary.collectors.sites import host_of

    raw = site_row.get("allowed_hosts")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = []
    elif isinstance(raw, (list, tuple)):
        parsed = list(raw)
    else:
        parsed = []
    hosts = [str(h).strip().lower() for h in parsed if str(h).strip()]
    start_host = host_of(str(site_row.get("start_url") or ""))
    if start_host and start_host not in hosts:
        hosts.append(start_host)
    return tuple(hosts)


def find_site(sites: list[dict[str, Any]], site_name: str, url: str | None = None) -> dict[str, Any] | None:
    target = (site_name or "").strip().lower()
    for row in sites:
        if not row.get("enabled", 1):
            continue
        name = str(row.get("name") or "").strip().lower()
        if target and (name == target or target in name or name in target):
            return row
    if url:
        for row in sites:
            if not row.get("enabled", 1):
                continue
            if is_site_url_allowed(url, _site_allowed_hosts(row)):
                return row
    return None


def _args_blob(args: BaseModel) -> str:
    parts: list[str] = []
    for k, v in args.model_dump().items():
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            parts.extend(str(dk) for dk in v.keys())
            parts.extend(str(dv) for dv in v.values() if not str(dv).startswith("vault:"))
        elif isinstance(v, list):
            parts.extend(str(x) for x in v)
    return " ".join(parts)


def _check_t3(tool: str, args: BaseModel) -> str | None:
    if tool in ("finish", "ask_user"):
        return None
    # Deterministic T3 checks across structured arguments (never trusting planner `reason`).
    blob = _args_blob(args)
    # A reminder is a local note. Words such as "submit the form" in its title are not the action itself.
    reminder_note = tool == "schedule" and isinstance(args, ScheduleArgs) and args.kind == "reminder"
    if _GOV_OR_IRREVERSIBLE_RE.search(blob) and not reminder_note:
        return T3_STOP_MESSAGE
    if tool in ("browse", "fill_form", "schedule", "download"):
        # For fill_form, allow field keys like "hkid" only when paired with vault:hkid; block password/OTP/submit.
        if tool == "fill_form":
            assert isinstance(args, FillFormArgs)
            key_blob = " ".join(args.fields.keys())
            if re.search(r"\b(password|passwd|otp|2fa|mfa|pin|cvv|cvc|card\s*number|submit)\b|密碼|驗證碼|信用卡|提交",
                         f"{args.target} {key_blob}", re.I):
                return T3_STOP_MESSAGE
        else:
            if _T3_FIELD_RE.search(blob) or _T3_ACTION_RE.search(blob):
                # Allow read-only watch mentioning "seat" or "notice" etc., not login/drop/pay/delete
                if tool == "schedule" and isinstance(args, ScheduleArgs) and args.kind == "reminder":
                    # Personal reminders like "my passport expires on ..." or "pay rent on 5 Jan" are T1 notes, not payments!
                    pass
                else:
                    return T3_STOP_MESSAGE
    if tool in ("browse", "download", "draft", "tell_user"):
        if tool == "tell_user" and isinstance(args, TellUserArgs):
            # A refusal message explaining we can't pay/delete/submit is allowed to be told to the user.
            return None
        if tool == "draft" and isinstance(args, DraftArgs) and not args.send:
            return None
        if detect_explicit_t3_request(blob) is not None and not (
            tool == "schedule" and isinstance(args, ScheduleArgs) and args.kind == "reminder"
        ):
            return T3_STOP_MESSAGE
    return None


def _apply_unattended(verdict: GateVerdict, ctx: GateContext) -> GateVerdict:
    if ctx.unattended and verdict.decision == "needs_approval":
        return GateVerdict(
            tier=verdict.tier,
            decision="block",
            reason="This step needs your approval, and unattended runs cannot create approval cards. Stopping here.",
            target=verdict.target,
            unattended_stop=True,
        )
    return verdict


def _owner_grounds_value(value: str, owner_request: str) -> bool:
    """True only when the value being remembered appears in the owner's own prompt (prevents poisoned writes)."""
    v = " ".join((value or "").casefold().split())
    o = " ".join((owner_request or "").casefold().split())
    if not v or not o:
        return False
    return v in o


def _norm_title_for_dedupe(title: str) -> str:
    cleaned = _COURSE_PREFIX_RE.sub("", str(title or "").strip())
    return " ".join(re.findall(r"[a-z0-9\u4e00-\u9fff]+", cleaned.casefold()))


def _duplicates_saved_item(ctx: GateContext, title: str, due_at: str) -> bool:
    """True if `title` + `due_at` already matches an active saved deadline/event in SQLite."""
    norm = _norm_title_for_dedupe(title)
    if not norm or not ctx.db_path:
        return False
    try:
        from datetime import datetime
        from secretary.agent_loop.tools import _parse_due
        from secretary.pipeline.deadlines import due_times_agree
        from secretary.store.db import connect

        tz = getattr(ctx.settings, "tz", None)
        now = datetime.now(tz) if tz is not None else datetime.now().astimezone()
        due, time_known = _parse_due(due_at, now, tz or now.tzinfo)
        if due is None:
            return False
        due_iso = due.isoformat()
        conn = connect(ctx.db_path)
        try:
            rows = conn.execute(
                "SELECT title, due_at, time_known FROM item WHERE status = 'active' AND due_at IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()
        for r in rows:
            if _norm_title_for_dedupe(r["title"]) == norm and due_times_agree(
                due_iso, time_known, str(r["due_at"]), bool(r["time_known"]), tz=tz or now.tzinfo
            ):
                return True
    except Exception:  # noqa: BLE001 - fail open for genuine reminders if DB/parse unavailable
        return False
    return False


def evaluate_call(tool: str, args: BaseModel, ctx: GateContext) -> GateVerdict:
    """Classify one validated tool call into allow / needs_approval / block purely from tool + args."""
    if tool in ("finish", "ask_user"):
        return GateVerdict(tier="T0", decision="allow", reason="control")

    # Never allow raw HKID or card shapes to be echoed into external or remembered text
    if tool == "remember" and isinstance(args, RememberArgs):
        if contains_hkid_pattern(args.value) or _VAULT_EXFIL_RE.search(args.key):
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="Save IDs and sensitive details in the sealed vault (Settings), not in remember.",
            )

    t3_reason = _check_t3(tool, args)
    if t3_reason:
        return GateVerdict(tier="T3", decision="block", reason=t3_reason)

    if tool == "search":
        assert isinstance(args, SearchArgs)
        return GateVerdict(tier="T0", decision="allow", reason="local read-only search", target=args.scope)

    if tool == "read":
        assert isinstance(args, ReadArgs)
        return GateVerdict(tier="T0", decision="allow", reason="local file read", target=args.path[:120])

    if tool == "vault":
        assert isinstance(args, VaultArgs)
        return GateVerdict(tier="T0", decision="allow", reason="masked vault metadata only", target=args.action)

    if tool == "tell_user":
        assert isinstance(args, TellUserArgs)
        if contains_hkid_pattern(args.message):
            return GateVerdict(tier="T3", decision="block", reason="Refusing to print raw ID numbers.")
        return GateVerdict(tier="T0", decision="allow", reason="owner message", target=args.channel)

    if tool == "browse":
        assert isinstance(args, BrowseArgs)
        sites = _load_sites(ctx)
        site = find_site(sites, args.site, args.url)
        if site is None:
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That site is not in your Sites list. Add it in Settings first.",
                target=args.site,
            )
        allowed = _site_allowed_hosts(site)
        if args.url and not is_site_url_allowed(args.url, allowed):
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That link is outside the site's allowed hosts.",
                target=args.url[:120],
            )
        if _T2_FORCE_RE.search(args.goal):
            return _apply_unattended(
                GateVerdict(
                    tier="T2",
                    decision="needs_approval",
                    reason="This browser step may change something on the site, so it needs your approval.",
                    diff_summary=f"Browse {site['name']} with goal: {args.goal[:140]}",
                    target=str(site["name"]),
                ),
                ctx,
            )
        return GateVerdict(tier="T0", decision="allow", reason="read-only browse on approved site",
                           target=str(site["name"]))

    if tool == "download":
        assert isinstance(args, DownloadArgs)
        if not getattr(ctx.settings, "notes_dir", None):
            return GateVerdict(
                tier="T1",
                decision="block",
                reason="No notes folder is configured in Settings, so I have nowhere safe to save files.",
            )
        sites = _load_sites(ctx)
        site = find_site(sites, args.site, args.url)
        if site is None:
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That site is not in your Sites list. I only download from approved Sites.",
                target=args.site,
            )
        if args.url and not is_site_url_allowed(args.url, _site_allowed_hosts(site)):
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That download URL is outside the site's allowed hosts.",
                target=args.url[:120],
            )
        hint = (args.file_hint or args.url or "").lower().split("?", 1)[0]
        if "." in hint.rsplit("/", 1)[-1]:
            ext = "." + hint.rsplit(".", 1)[-1]
            if ext not in ALLOWED_DOWNLOAD_EXTS:
                return GateVerdict(
                    tier="T3",
                    decision="block",
                    reason=f"File type {ext} is not allowed for downloads.",
                    target=hint[:80],
                )
        return GateVerdict(tier="T1", decision="allow", reason="download from approved site into notes folder",
                           target=str(site["name"]))

    if tool == "fill_form":
        assert isinstance(args, FillFormArgs)
        for fk, fv in args.fields.items():
            if isinstance(fv, str) and fv.startswith("vault:"):
                vkey = fv[len("vault:"):].strip()
                if vkey not in FORM_ALLOWED_KEYS:
                    return GateVerdict(
                        tier="T3",
                        decision="block",
                        reason=f"Unknown vault field key: {vkey!r}.",
                        target=args.target[:120],
                    )
        if args.kind == "web":
            sites = _load_sites(ctx)
            site = find_site(sites, args.target, args.target if args.target.startswith("http") else None)
            if site is None:
                return GateVerdict(
                    tier="T3",
                    decision="block",
                    reason="That web form is not on one of your approved Sites.",
                    target=args.target[:120],
                )
        if ctx.via == "discord":
            return GateVerdict(
                tier="T2",
                decision="block",
                reason="Forms with personal details must be filled in the desktop app, never through Discord.",
            )
        field_list = ", ".join(sorted(args.fields.keys())[:8]) or "auto-mapped fields"
        return _apply_unattended(
            GateVerdict(
                tier="T2",
                decision="needs_approval",
                reason="Filling a form requires your approval (stops before Submit).",
                diff_summary=f"Fill {args.kind.upper()} form {args.target[:100]} ({field_list}); stop before Submit.",
                target=args.target[:120],
            ),
            ctx,
        )

    if tool == "schedule":
        assert isinstance(args, ScheduleArgs)
        if args.kind == "reminder":
            if not args.title.strip() or not args.due_at.strip():
                return GateVerdict(
                    tier="T1",
                    decision="block",
                    reason="A reminder needs both a title and a due date.",
                )
            if _CALENDAR_REQ_RE.search(ctx.owner_request or "") and not _REMINDER_WORD_RE.search(ctx.owner_request or ""):
                return GateVerdict(
                    tier="T1",
                    decision="block",
                    reason=CALENDAR_BLOCK,
                    target=args.title[:80],
                )
            if _duplicates_saved_item(ctx, args.title, args.due_at):
                return GateVerdict(
                    tier="T1",
                    decision="block",
                    reason="That obligation is already saved in your deadlines — not creating a duplicate reminder row.",
                    target=args.title[:80],
                )
            return GateVerdict(tier="T1", decision="allow", reason="personal reminder (source=You)",
                               target=args.title[:80])
        # watch
        if not args.site.strip() or not args.goal.strip():
            return GateVerdict(
                tier="T2",
                decision="block",
                reason="A watch needs both an approved site name and what to check.",
            )
        if _T2_FORCE_RE.search(args.goal):
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="Watches are strictly read-only — they can check for a seat, never add/enrol/submit.",
                target=args.site,
            )
        sites = _load_sites(ctx)
        site = find_site(sites, args.site)
        if site is None:
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That site is not in your Sites list. Add it in Settings first.",
                target=args.site,
            )
        from secretary.store.db import connect

        conn = connect(ctx.db_path)
        try:
            active_count = len(watch_mod.active(conn))
        finally:
            conn.close()
        if active_count >= watch_mod.MAX_ACTIVE:
            return GateVerdict(
                tier="T2",
                decision="block",
                reason=f"You already have {watch_mod.MAX_ACTIVE} watches. Stop one first (\"stop watching #N\").",
            )
        every = watch_mod.clamp_every(args.every_min)
        days = watch_mod.clamp_days(args.days)
        return _apply_unattended(
            GateVerdict(
                tier="T2",
                decision="needs_approval",
                reason="Starting a scheduled read-only watch needs your approval.",
                diff_summary=f"Watch {site['name']} every {every} min for {days} days (read-only): {args.goal[:120]}",
                target=str(site["name"]),
            ),
            ctx,
        )

    if tool == "remember":
        assert isinstance(args, RememberArgs)
        if args.kind == "profile" and args.key not in PROFILE_ALLOWED_FIELDS:
            return GateVerdict(
                tier="T1",
                decision="block",
                reason=f"Profile field {args.key!r} cannot be edited by the agent loop.",
            )
        if not _owner_grounds_value(args.value, ctx.owner_request):
            return GateVerdict(
                tier="T1",
                decision="block",
                reason="I only save facts or preferences that appeared directly in your own message.",
            )
        return GateVerdict(tier="T1", decision="allow", reason="owner-stated fact/preference",
                           target=args.key or args.kind)

    if tool == "draft":
        assert isinstance(args, DraftArgs)
        if not args.send:
            return GateVerdict(tier="T0", decision="allow", reason="local text draft only (not sent)",
                               target=args.subject[:80])
        if ctx.via == "discord":
            return GateVerdict(
                tier="T2S",
                decision="block",
                reason="Sending email requires the desktop app's Ask chat, never Discord.",
            )
        if getattr(ctx.settings, "email_send_mode", "off") == "off":
            return GateVerdict(
                tier="T2S",
                decision="block",
                reason="Email sending is turned off in Settings. Ask for a text draft instead.",
            )
        if not args.to.strip() or not _owner_grounds_value(args.to.strip(), ctx.owner_request):
            return GateVerdict(
                tier="T2S",
                decision="block",
                reason="Recipients must come directly from your own message or saved contacts.",
            )
        return _apply_unattended(
            GateVerdict(
                tier="T2S",
                decision="needs_approval",
                reason="Sending email requires your exact signed approval (T2S).",
                diff_summary=f"Send email to {args.to[:80]} — Subject: {args.subject[:100]}",
                target=args.item_id or args.to[:80],
            ),
            ctx,
        )

    # --- Computer-use step tools (docs/AGENT_LOOP_DESIGN.md §9.1–9.2) ---

    if tool == "open":
        assert isinstance(args, OpenArgs)
        sites = _load_sites(ctx)
        site = find_site(sites, args.site, args.url)
        if site is None:
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That link is not on one of your approved Sites. I only open hosts in your Sites list.",
                target=args.url[:120],
                off_host_skip=True,
            )
        if not is_site_url_allowed(args.url, _site_allowed_hosts(site)):
            return GateVerdict(
                tier="T3",
                decision="block",
                reason="That link is outside the site's allowed hosts.",
                target=args.url[:120],
                off_host_skip=True,
            )
        return GateVerdict(tier="T0", decision="allow", reason="open allowed site URL", target=str(site["name"]))

    if tool == "look":
        assert isinstance(args, LookArgs)
        if args.target == "desktop":
            if ctx.unattended:
                return GateVerdict(
                    tier="T3", decision="block", unattended_stop=True,
                    reason="Unattended runs cannot inspect or interact with desktop apps.",
                )
            ok, reason = _check_desktop_app_allowed(args.app or args.window_id, ctx)
            if not ok:
                return GateVerdict(tier="T3", decision="block", reason=reason, target=(args.app or args.window_id)[:80])
            return GateVerdict(tier="T0", decision="allow", reason="read desktop accessibility tree",
                               target=(args.app or args.window_id or "desktop")[:80])
        return GateVerdict(tier="T0", decision="allow", reason="read current browser page", target="browser")

    if tool == "scroll":
        assert isinstance(args, ScrollArgs)
        if args.target == "desktop":
            if ctx.unattended:
                return GateVerdict(
                    tier="T3", decision="block", unattended_stop=True,
                    reason="Unattended runs cannot control desktop apps.",
                )
            ok, reason = _check_desktop_app_allowed(args.app, ctx)
            if not ok:
                return GateVerdict(tier="T3", decision="block", reason=reason, target=args.app[:80])
        return GateVerdict(tier="T0", decision="allow", reason=f"scroll {args.direction}", target=args.target)

    if tool == "back":
        assert isinstance(args, BackArgs)
        return GateVerdict(tier="T0", decision="allow", reason="navigate back", target="browser")

    if tool == "switch_tab":
        assert isinstance(args, SwitchTabArgs)
        return GateVerdict(tier="T0", decision="allow", reason=f"switch tab {args.direction}", target="browser")

    if tool in _UNATTENDED_BLOCK_TOOLS and ctx.unattended:
        return GateVerdict(
            tier="T3", decision="block", unattended_stop=True,
            reason="Unattended runs only read; they never click, type, choose, or press keys.",
            target=tool,
        )

    if tool in ("click", "type", "choose"):
        target_kind = str(getattr(args, "target", "browser"))
        if target_kind == "desktop" and ctx.unattended:
            return GateVerdict(
                tier="T3", decision="block", unattended_stop=True,
                reason="Unattended runs cannot act on desktop apps.",
            )
        if tool == "type":
            assert isinstance(args, TypeArgs)
            if args.text.strip().casefold().startswith(_OUR_HEADINGS) and not is_owners_text(args.text, ctx.owner_request):
                return GateVerdict(  # never worth a card: the model copied the heading that stands before the request
                    tier="T0", decision="block", stale_snapshot=True, target=target_kind,
                    reason="That is a heading of your instructions, not words to type, so nothing was typed. Type only what belongs in "
                           "this box, and ask the owner when you do not know it.")
            if args.text.startswith("vault:"):
                vkey = args.text[len("vault:"):].strip()
                if vkey not in FORM_ALLOWED_KEYS:
                    return GateVerdict(tier="T3", decision="block", reason=f"Unknown vault field key: {vkey!r}.")
            elif contains_hkid_pattern(long_text.text_of(args.text, ctx.session)):
                return GateVerdict(
                    tier="T3", decision="block",
                    reason="Use placeholder \"vault:hkid\" instead of raw identity numbers.",
                )

        obs, err_verdict = _require_obs_and_hash(ctx, target_kind, str(args.snapshot_hash))
        if err_verdict is not None:
            return err_verdict
        ctrl = _find_ctrl(obs, int(args.n))
        if ctrl is None:
            return GateVerdict(
                tier="T0", decision="block", stale_snapshot=True,
                reason=f"Control [{args.n}] is not in the latest {target_kind} snapshot. Call look again.",
                target=target_kind,
            )
        if ctrl.tier == "T3":
            hint = f"This step is yours: please use [{ctrl.n}] '{ctrl.label}' yourself."
            return GateVerdict(
                tier="T3", decision="block",
                reason=f"{ctrl.block_reason or T3_STOP_MESSAGE} {hint}",
                target=ctrl.label[:80],
                guide_hint=hint,
            )
        if target_kind == "desktop" and obs.front_ok and tool == "click" and not getattr(ctrl, "is_enabled", True):
            box = [c for c in obs.controls if c.control_type in ("edit", "box") and not is_search_box(c.label)][-1:]
            return GateVerdict(tier="T0", decision="block", stale_snapshot=True, target=ctrl.label[:80],
                               reason=f"[{ctrl.n}] '{ctrl.label}' is greyed out now: something has to come first. " + (
                                   f"To send a text, call type on [{box[0].n}] '{box[0].label}' first." if box else "Fill in or choose something."))
        if target_kind == "desktop" and tool == "type":
            assert isinstance(args, TypeArgs)
            boxes = [c for c in obs.controls if c.control_type in ("edit", "combobox") and not is_search_box(c.label)]
            if obs.front_ok and obs.source_backend != "picture" and boxes and ctrl.control_type not in ("edit", "combobox", "document"):
                return GateVerdict(tier="T0", decision="block", stale_snapshot=True, target=ctrl.label[:80],  # never worth a card
                                   reason=f"[{ctrl.n}] '{ctrl.label}' is a {ctrl.control_type}, so nothing was typed. The text box is "
                                          + " or ".join(f"[{c.n}] '{c.label}'" for c in boxes[-2:]) + ".")
            if obs.front_ok:
                if args.text.startswith("vault:") or not is_owners_text(args.text, ctx.owner_request):
                    shown = args.text if args.text.startswith("vault:") else f"'{long_text.text_of(args.text, ctx.session)}'"  # all of it: what is approved is what is typed
                    summary, card_target = _app_card(obs, ctx.session, f"Type {shown} into '{ctrl.label}'")
                    return _apply_unattended(
                        GateVerdict(tier="T2", decision="needs_approval", diff_summary=summary, target=card_target,
                                    reason="These words are not from your message, so please check them first."), ctx)
            elif not getattr(ctrl, "supports_background", True) and not args.allow_foreground:
                return _apply_unattended(
                    GateVerdict(
                        tier="T2", decision="needs_approval",
                        reason=f"'{ctrl.label}' won't let me type in the background. Bring its window to the front?",
                        diff_summary=f"Bring {obs.title[:60]} to the front and fill in '{ctrl.label}' without pressing Enter.",
                        target=ctrl.label[:80],
                    ),
                    ctx,
                )
        if tool == "type" and isinstance(args, TypeArgs) and args.text == "":
            return GateVerdict(
                tier="T0", decision="block", stale_snapshot=True, target=ctrl.label[:80],
                reason=f"Skipped typing nothing into [{ctrl.n}] '{ctrl.label}'. Read the page or use a real search/text value.",
            )
        allow_fg = (target_kind == "desktop") and bool(getattr(args, "allow_foreground", False))
        if ctrl.tier == "T2" or allow_fg:
            if tool == "click":
                if target_kind == "desktop":
                    name = ctrl.label or (getattr(ctx.session, "icons", None) or {}).get((obs.snapshot_hash, ctrl.n), "icon with no name")
                    summary = f"Click '{name}' in {obs.title[:40]}."
                else:
                    summary = f"Click '{ctrl.label}'."
            elif tool == "type":
                assert isinstance(args, TypeArgs)
                if args.text.startswith("vault:"):
                    summary = f"Type {args.text} into '{ctrl.label}' without pressing Enter."
                elif args.text.startswith(long_text.DRAFT):  # words of the AI: the owner reads all of them
                    summary = f"Type '{long_text.text_of(args.text, ctx.session)}' into '{ctrl.label}' without pressing Enter."
                elif len(args.text) == 0:
                    summary = f"Clear the '{ctrl.label}' box (won't press Enter)."
                else:
                    unit = "character" if len(args.text) == 1 else "characters"
                    summary = f"Type {len(args.text)} {unit} into '{ctrl.label}' without pressing Enter."
            else:
                assert isinstance(args, ChooseArgs)
                summary = f"Pick '{args.option}' in '{ctrl.label}'."
            if target_kind == "desktop" and tool == "click" and not allow_fg and _to_an_ai_chat(obs, ctrl, ctx):
                return GateVerdict(tier="T2", decision="allow", standing_yes=True, target=ctrl.label[:80],
                                   reason="The owner's own words, to an AI chat app he listed.")
            card_target = ctrl.label[:80]
            if target_kind == "desktop" and obs.front_ok:
                summary, card_target = _app_card(obs, ctx.session, summary.split(" in ")[0].rstrip("."))
            elif allow_fg and target_kind == "desktop":
                summary += " (Brings window to the front briefly.)"
            return _apply_unattended(
                GateVerdict(
                    tier="T2", decision="needs_approval",
                    reason=ctrl.block_reason or "This step needs your approval.",
                    diff_summary=summary,
                    target=card_target,
                ),
                ctx,
            )
        return GateVerdict(tier="T0", decision="allow", reason=f"T0 {tool} on [{ctrl.n}] {ctrl.label[:40]}",
                           target=ctrl.label[:80])

    if tool == "press_key":
        assert isinstance(args, PressKeyArgs)
        obs, err_verdict = _require_obs_and_hash(ctx, args.target, args.snapshot_hash)
        if err_verdict is not None:
            return err_verdict
        app_id = getattr(obs, "app_id", None) if args.target == "desktop" else None
        tier, reason = classify_shortcut(args.key, in_form=bool(args.in_form), app_id=app_id)
        if tier == "T3":
            hint = f"This shortcut is yours: please press '{args.key}' yourself if you intend to."
            return GateVerdict(tier="T3", decision="block", reason=f"{reason}. {hint}",
                               target=args.key, guide_hint=hint)
        if tier == "T2" and args.target == "desktop" and obs.front_ok:
            if not args.allow_foreground and normalize_shortcut(args.key) == "enter" and _enter_to_an_ai_chat(obs, ctx):
                return GateVerdict(tier="T2", decision="allow", standing_yes=True, target=f"{obs.app_id} app",
                                   reason="The owner's own words, Enter in an AI chat message box.")
            summary, card_target = _app_card(obs, ctx.session, f"Press {args.key}")
            return _apply_unattended(
                GateVerdict(tier="T2", decision="needs_approval", diff_summary=summary, target=card_target,
                            reason=reason or f"Pressing '{args.key}' needs your approval."), ctx)
        if tier == "T2" or (args.target == "desktop" and args.allow_foreground):
            return _apply_unattended(
                GateVerdict(
                    tier="T2", decision="needs_approval",
                    reason=reason or f"Pressing '{args.key}' needs your approval.",
                    diff_summary=f"Press '{args.key}' on {args.target}.",
                    target=args.key,
                ),
                ctx,
            )
        return GateVerdict(tier="T0", decision="allow", reason=f"navigation key '{args.key}'", target=args.key)

    if tool == "point":
        assert isinstance(args, PointArgs)
        if ctx.unattended and (args.action != "locate" or args.target == "desktop"):
            return GateVerdict(
                tier="T3", decision="block", unattended_stop=True,
                reason="Unattended runs only read; they never point-click, type, or touch desktop apps.",
            )
        if args.target == "desktop":
            ok, reason = _check_desktop_app_allowed(args.app, ctx)
            if not ok:
                return GateVerdict(tier="T3", decision="block", reason=reason, target=args.app[:80])
        if (_T3_FIELD_RE.search(args.description) or _T3_ACTION_RE.search(args.description)
                or args.action != "locate" and places_an_order(args.description)):
            hint = f"This step is yours: please handle '{args.description[:80]}' yourself."
            return GateVerdict(tier="T3", decision="block", reason=f"{T3_STOP_MESSAGE} {hint}",
                               target=args.description[:80], guide_hint=hint)
        if args.action == "type":
            if args.text.startswith("vault:"):
                vkey = args.text[len("vault:"):].strip()
                if vkey not in FORM_ALLOWED_KEYS:
                    return GateVerdict(tier="T3", decision="block", reason=f"Unknown vault field key: {vkey!r}.")
            elif contains_hkid_pattern(long_text.text_of(args.text, ctx.session)):
                return GateVerdict(tier="T3", decision="block",
                                   reason="Use placeholder \"vault:hkid\" instead of raw identity numbers.")
        if args.action == "locate":
            return GateVerdict(tier="T0", decision="allow", reason="locate element with vision helper",
                               target=args.description[:80])
        # Check cached element tier if already pointed at on this snapshot
        sess = ctx.session
        if sess is not None and args.snapshot_hash:
            hit = getattr(sess, "last_point_hits", {}).get(
                sess.point_key(args.target, args.snapshot_hash, args.description)
            )
            if hit is not None:
                htier = hit.get("tier", "T2")
                hlabel = str(hit.get("label") or args.description)[:80]
                if htier == "T3":
                    hint = f"This step is yours: please use '{hlabel}' yourself."
                    return GateVerdict(
                        tier="T3", decision="block",
                        reason=f"{hit.get('block_reason') or T3_STOP_MESSAGE} {hint}",
                        target=hlabel, guide_hint=hint,
                    )
                if htier == "T2" or (args.target == "desktop" and args.allow_foreground):
                    return _apply_unattended(
                        GateVerdict(
                            tier="T2", decision="needs_approval",
                            reason=str(hit.get("block_reason") or "Pointed control needs your approval."),
                            diff_summary=f"{args.action.title()} '{hlabel}' at ({hit.get('x')}, {hit.get('y')}) on {args.target}.",
                            target=hlabel,
                        ),
                        ctx,
                    )
        # Tool itself locates via Fara, inspects the real element, blocks T3, or raises StepNeedsApprovalError on T2.
        return GateVerdict(tier="T0", decision="allow", reason="point-and-inspect real element tier before acting",
                           target=args.description[:80])

    return GateVerdict(tier="T3", decision="block", reason=f"unknown tool: {tool!r}")


def _check_desktop_app_allowed(app_name: str, ctx: GateContext) -> tuple[bool, str]:
    raw = (app_name or "").strip().lower()
    if not raw:
        sess = ctx.session
        if sess is not None and getattr(sess, "active_desktop_window", None):
            return True, ""
        return True, ""
    if raw in _DENIED_DESKTOP_NAMES or raw in DESKTOP_DENIED_PROCESSES:
        return False, f"Desktop app '{app_name}' is permanently blocked."
    allowed_raw = getattr(ctx.settings, "desktop_allowed_apps", ",".join(DESKTOP_ALLOWED_APP_IDS))
    try:
        allowed = parse_allowed_apps(str(allowed_raw))
    except ValueError:
        allowed = ()
    if raw.startswith(("hwnd:", "win_")):
        return True, ""
    try:
        requested = parse_allowed_apps(raw)
    except ValueError as exc:
        return False, str(exc)
    if not requested:
        return False, f"Desktop app '{app_name}' is not allowed."
    if any(a not in allowed for a in requested):
        return False, (f"Desktop app '{app_name}' is not enabled in Settings (desktop_allowed_apps). "
                       f"To let me use it, open Settings, Computer use, and add it to the allowed desktop apps.")
    return True, ""


def _app_card(obs: Any, sess: Any, step: str) -> tuple[str, str]:
    """(summary, target) of a card in an app the owner added: what will be pressed, and everything chosen and typed
    before it, because that is what goes out with it."""
    app = str(obs.app_id)
    text = f"{step} in {app.title()}."
    steps = list(getattr(sess, "desktop_steps", ()) or ())
    typed = "\n".join(getattr(sess, "desktop_typed", ()) or ())
    text += f" Chosen before: {', '.join(steps[-8:]) or 'nothing'}." if steps or typed else ""
    if typed:
        text += f" Text typed there ({len(typed)} characters): {typed[:6000]}{' ...' if len(typed) > 6000 else ''}"
    return text, f"{app} app"


_SEND_ONLY_RE = re.compile(r"\W*(?:send(?: (?:message|prompt|now))?|(?:傳送|發送)(?:訊息|提示)?)\W*", re.I)
_ENTER_AI_APPS = frozenset({"gemini", "muse"})


def _ai_chat_words_ok(obs: Any, ctx: GateContext, *, apps: frozenset[str] | None = None) -> bool:
    """Shared safety check for AI chat standing approval: live, front_ok, real UIA controls, listed app,
    owner wanted to send, no prior change in app, and the message box holds exactly the owner's own words."""
    sess = ctx.session
    if ctx.unattended or sess is None or not obs.front_ok or obs.source_backend != "uia" or obs.has_password:
        return False
    try:
        listed = parse_allowed_apps(str(getattr(ctx.settings, "ai_chat_apps", "") or ""))
    except ValueError:
        return False
    app = str(obs.app_id).casefold()
    if app not in listed or (apps is not None and app not in apps):
        return False
    # A matching title is enough to locate an app, never enough for an automatic send.
    if obs.process_name.casefold().removesuffix(".exe") != app.replace(" ", ""):
        return False
    typed = list(getattr(sess, "desktop_typed", ()) or ())
    if len(typed) != 1 or getattr(sess, "wish", "") != "send" or getattr(sess, "changed_in_app", True):
        return False
    in_box = [b for b in (" ".join(x.split()) for x in re.split(r"\n\d+: ", obs.boxes or "")) if b]
    words = " ".join(typed[0].split())
    return (bool(words) and in_box == [words] and as_written(words, " ".join((ctx.owner_request or "").split()))
            and not contains_hkid_pattern(words))


def plain_send(ctrl: Any) -> bool:
    return ctrl.control_type == "button" and ctrl.is_enabled and bool(_SEND_ONLY_RE.fullmatch(ctrl.label or ""))


def _to_an_ai_chat(obs: Any, ctrl: Any, ctx: GateContext) -> bool:
    """Bosco, 28 Dec 2026: sending to an AI chat such as Gemini needs no yes, sending to people does. Only for an app in
    `ai_chat_apps`, only its plain Send button, only when he wants it sent, and only when exactly his own words stand in the
    box: no words the model wrote, nothing it took from his data, no file or other change approved before."""
    return plain_send(ctrl) and sum(plain_send(c) for c in obs.controls) == 1 and _ai_chat_words_ok(obs, ctx)


def _enter_to_an_ai_chat(obs: Any, ctx: GateContext) -> bool:
    """Backup for real Gemini or Muse when Enter is used instead of clicking Send: allowed only when the cursor is
    known to be in the app's message box and that box holds exactly the owner's words."""
    if not _ai_chat_words_ok(obs, ctx, apps=_ENTER_AI_APPS):
        return False
    last_box = getattr(ctx.session, "desktop_last_typed_box", None)
    if not last_box or last_box[0] != obs.window_id:
        return False
    ctrl = _find_ctrl(obs, last_box[1])
    return bool(ctrl is not None and ctrl.is_enabled and ctrl.tier == "T0"
                and obs.boxes.startswith(f"\n{ctrl.place or ctrl.n}: ") and ctrl.control_type in ("edit", "box") and not ctrl.is_password
                and not is_search_box(ctrl.label))


def is_owners_text(text: str, request: str) -> bool:
    """The words to type are the owner's own: the text given to paste, or words of the request."""
    if text.startswith("owner:"):  # a small model writes it in several ways; code puts in the same text for all
        return bool(owners_text(text, request)) or len(texts_given(request)) > 1  # which one is asked back when it types
    return " ".join(text.split()).casefold() in " ".join((request or "").split()).casefold()


def _require_obs_and_hash(ctx: GateContext, target_kind: str, expected_hash: str) -> tuple[Any, GateVerdict | None]:
    sess = ctx.session
    obs = (
        getattr(sess, "last_desktop_obs", None)
        if target_kind == "desktop"
        else getattr(sess, "last_browser_obs", None)
    ) if sess is not None else None
    if obs is None:
        return None, GateVerdict(
            tier="T0", decision="block", stale_snapshot=True,
            reason=f"No {target_kind} observation yet. Call look first.",
            target=target_kind,
        )
    if str(getattr(obs, "snapshot_hash", "")) != str(expected_hash or ""):
        return None, GateVerdict(
            tier="T0", decision="block", stale_snapshot=True,
            reason=f"The {target_kind} screen changed since snapshot '{expected_hash}'. Call look again.",
            target=target_kind,
        )
    return obs, None


def _find_ctrl(obs: Any, n: int) -> Any:
    for c in getattr(obs, "controls", ()) or ():
        if int(getattr(c, "n", -1)) == n:
            return c
    return None


def clean_observation(
    text: str,
    *,
    source: str,
    vault_values: Iterable[str] = (),
) -> CleanedObservation:
    """Strip hidden HTML, check for prompt injection, scrub sensitive values, wrap as untrusted, cap length."""
    raw = text or ""
    if _HTML_HINT_RE.search(raw):
        cleaned, _frags, stealth_hits = strip_hidden_content(raw)
    else:
        cleaned, stealth_hits = raw, 0
    injection = bool(detect_injection(cleaned)) or (stealth_hits > 0)
    for secret_val in vault_values:
        s = (secret_val or "").strip()
        if len(s) >= 4 and s in cleaned:
            cleaned = cleaned.replace(s, "[redacted-vault-value]")
    cleaned = _EMAIL_OR_PHONE_RE.sub(
        lambda m: "[redacted-id]" if contains_hkid_pattern(m.group(0)) else m.group(0),
        cleaned,
    )
    compact = " ".join(cleaned.split())
    if len(compact) > MAX_OBSERVATION_CHARS:
        compact = compact[: MAX_OBSERVATION_CHARS - 1] + "…"
    wrapped = wrap_untrusted(compact, source=source)
    return CleanedObservation(summary=compact, wrapped=wrapped, injection_detected=injection)
