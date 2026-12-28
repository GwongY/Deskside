"""Home and life reminders (Part 2): pure scheduling + SQLite loader.

No local AI is called here. Time is always passed in.
Rules:
- Bill: 3 days before, and on the morning of the day.
- Renewal: 30 days, 7 days, and 1 day before.
- Appointment: the day before, and 2 hours before if the time is known.
- Pickup: the day before the last day.
- Day-level items due for reminder right now go in ONE morning message (not one each).
- Both the morning message and the 2-hour appointment reminder are outside the daily limit.
- Quiet hours and pause still hold; a reminder due during quiet hours shifts to their end,
  and is dropped if that would be at or after the event.
- After the PC was off, send only the latest missed stage per item.
- Done, snoozed, suspicious, and "not relevant" (dismissed) items are silent.
- Moving an item's date starts its stages again (the key includes the due date).
- Bill reminders never contain a link, amount, or account number; they say:
  "If the message gave an amount, it is in the app. Pay in the company's own app or website."
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from secretary.bot import messages
from secretary.config import Settings
from secretary.prefs import ProactivePrefs, is_quiet_hours, load_proactive_prefs
from secretary.store import repo

LifeKind = Literal["bill", "renewal", "appointment", "pickup"]
LIFE_KINDS: tuple[LifeKind, ...] = ("bill", "renewal", "appointment", "pickup")

DEFAULT_MORNING_TIME = time(9, 0)
BILL_FOOTER = "If the message gave an amount, it is in the app. Pay in the company's own app or website."
OPT_OUT_EN = 'To turn these off, say "stop bill reminders".'

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_AMT_RE = re.compile(r"(?:HK\$|HKD|\$|USD|CNY|RMB|GBP|EUR)\s*\d[\d,]*(?:\.\d{1,2})?", re.IGNORECASE)
_ACCT_RE = re.compile(r"(?:\*{2,}\s*\d{3,6}|\b\d{6,}\b)")


@dataclass(frozen=True)
class LifeItem:
    item_id: int
    life_kind: LifeKind
    title: str
    due_date: str  # YYYY-MM-DD
    due_at: datetime | None
    time_known: bool
    status: str
    suspicious: bool
    snoozed_until: datetime | None = None
    source_label: str = ""
    evidence_quote: str = ""


@dataclass(frozen=True)
class LifeStage:
    stage: str           # "30d" | "7d" | "3d" | "1d" | "morning" | "2h"
    fire_at: datetime    # when the reminder becomes due (after quiet-hours shift)
    expires_at: datetime # never send at or after this instant
    key: str             # life:<item_id>:<due_date>:<stage> (date change restarts stages)


@dataclass(frozen=True)
class LifeReminder:
    key: str
    kind: str                      # "life" (outside daily limit)
    member_keys: tuple[str, ...]   # every life:<id>:<date>:<stage> covered
    text: str                      # Discord / full plain text (no links/amounts/accounts)
    plain_text: str                # Dashboard Home text (textContent only)
    win_title: str                 # Windows notification title (locked-screen safe)
    win_body: str                  # Windows notification body (locked-screen safe)
    win_full_title: str            # Windows notification title when show_titles=True
    win_full_body: str             # Windows notification body when show_titles=True
    has_bill: bool = False
    is_urgent_2h: bool = False


def strip_sensitive(text: str, limit: int = 100) -> str:
    """Remove links, currency amounts, and account/long digit strings from reminder text."""
    s = _URL_RE.sub("", str(text or ""))
    s = _AMT_RE.sub("", s)
    s = _ACCT_RE.sub("", s)
    s = " ".join(s.split())
    return s[:limit] + ("…" if len(s) > limit else "")


def _defang(text: str, limit: int = 100) -> str:
    return messages._plain_defanged(strip_sensitive(text, limit))


def _is_quiet(dt: datetime, quiet_start: time, quiet_end: time) -> bool:
    p = ProactivePrefs(quiet_start=quiet_start, quiet_end=quiet_end)
    return is_quiet_hours(dt.time(), p)


def _push_past_quiet(dt: datetime, tz: ZoneInfo, quiet_start: time, quiet_end: time) -> datetime:
    """If `dt` falls in quiet hours, shift it forward to the end of quiet hours."""
    local = dt.astimezone(tz)
    if quiet_start == quiet_end or not _is_quiet(local, quiet_start, quiet_end):
        return local
    end_today = datetime.combine(local.date(), quiet_end, tzinfo=tz)
    if end_today > local:
        return end_today
    return datetime.combine(local.date() + timedelta(days=1), quiet_end, tzinfo=tz)


def stage_key(item_id: int, due_date: str, stage: str) -> str:
    return f"life:{item_id}:{due_date}:{stage}"


def plain_due_words(due_date_str: str | None, *, today: date, zh: bool = False) -> str:
    if not due_date_str:
        return "冇日期" if zh else "No date"
    try:
        d = date.fromisoformat(due_date_str)
    except ValueError:
        return due_date_str
    diff = (d - today).days
    if zh:
        if diff == 0:
            return "今日"
        if diff == 1:
            return "聽日"
        if diff == -1:
            return "尋日"
        if diff > 1:
            return f"{diff}日後"
        return f"{-diff}日前"
    if diff == 0:
        return "today"
    if diff == 1:
        return "tomorrow"
    if diff == -1:
        return "yesterday"
    if diff > 1:
        return f"in {diff} days"
    return f"{-diff} days ago"


def stages_for_item(
    item: LifeItem,
    *,
    tz: ZoneInfo,
    morning_time: time = DEFAULT_MORNING_TIME,
    quiet_start: time = time(22, 0),
    quiet_end: time = time(8, 0),
) -> list[LifeStage]:
    """Return ordered reminder stages for one item (quiet-hours adjusted, expired dropped)."""
    try:
        d = date.fromisoformat(item.due_date)
    except (ValueError, TypeError):
        return []

    end_of_day = datetime.combine(d + timedelta(days=1), time(0, 0), tzinfo=tz)
    local_due = item.due_at.astimezone(tz) if item.due_at is not None else None
    event_end = local_due if (item.time_known and local_due is not None) else end_of_day

    raw: list[tuple[str, datetime, datetime]] = []
    if item.life_kind == "bill":
        raw.append(("3d", datetime.combine(d - timedelta(days=3), morning_time, tzinfo=tz), end_of_day))
        raw.append(("morning", datetime.combine(d, morning_time, tzinfo=tz), end_of_day))
    elif item.life_kind == "renewal":
        raw.append(("30d", datetime.combine(d - timedelta(days=30), morning_time, tzinfo=tz), end_of_day))
        raw.append(("7d", datetime.combine(d - timedelta(days=7), morning_time, tzinfo=tz), end_of_day))
        raw.append(("1d", datetime.combine(d - timedelta(days=1), morning_time, tzinfo=tz), end_of_day))
    elif item.life_kind == "appointment":
        raw.append(("1d", datetime.combine(d - timedelta(days=1), morning_time, tzinfo=tz), event_end))
        if item.time_known and local_due is not None:
            raw.append(("2h", local_due - timedelta(hours=2), local_due))
    elif item.life_kind == "pickup":
        raw.append(("1d", datetime.combine(d - timedelta(days=1), morning_time, tzinfo=tz), end_of_day))

    out: list[LifeStage] = []
    for stage_name, fire_dt, exp_dt in raw:
        shifted = _push_past_quiet(fire_dt, tz, quiet_start, quiet_end)
        if shifted >= exp_dt:
            # Never send after the event / day ends
            continue
        out.append(LifeStage(
            stage=stage_name,
            fire_at=shifted,
            expires_at=exp_dt,
            key=stage_key(item.item_id, item.due_date, stage_name),
        ))
    out.sort(key=lambda s: s.fire_at)
    return out


def due_stages(
    items: list[LifeItem],
    *,
    now: datetime,
    tz: ZoneInfo,
    sent_keys: set[str] | frozenset[str] = frozenset(),
    morning_time: time = DEFAULT_MORNING_TIME,
    quiet_start: time = time(22, 0),
    quiet_end: time = time(8, 0),
) -> list[tuple[LifeItem, LifeStage]]:
    """Return (item, latest_due_stage) pairs that should be sent at `now`.

    Pure function:
    - Done, snoozed, suspicious, and not-relevant (dismissed) items are silent.
    - After the PC was off, only the latest missed stage for each item is returned.
    - Already-sent stages are skipped.
    """
    local_now = now.astimezone(tz)
    out: list[tuple[LifeItem, LifeStage]] = []
    for it in items:
        if it.life_kind not in LIFE_KINDS:
            continue
        if it.status != "active" or it.suspicious:
            continue
        if it.snoozed_until is not None and it.snoozed_until > now:
            continue
        stages = stages_for_item(
            it,
            tz=tz,
            morning_time=morning_time,
            quiet_start=quiet_start,
            quiet_end=quiet_end,
        )
        # Active stages whose window is open right now
        eligible = [s for s in stages if s.fire_at <= local_now < s.expires_at]
        if not eligible:
            continue
        # Only the latest missed stage
        latest = eligible[-1]
        if latest.key in sent_keys:
            continue
        out.append((it, latest))
    return out


def _kind_noun(kind: LifeKind, count: int) -> str:
    sing = {"bill": "bill", "renewal": "renewal", "appointment": "appointment", "pickup": "item to collect"}
    plur = {"bill": "bills", "renewal": "renewals", "appointment": "appointments", "pickup": "items to collect"}
    return sing[kind] if count == 1 else plur[kind]


def _locked_summary(pairs: list[tuple[LifeItem, LifeStage]], *, today: date) -> tuple[str, str]:
    """Count-only notification text safe for a locked Windows screen (no titles, no amounts)."""
    if len(pairs) == 1:
        it, st = pairs[0]
        noun = _kind_noun(it.life_kind, 1)
        when = f"today at {it.due_at:%H:%M}" if st.stage == "2h" and it.due_at else plain_due_words(it.due_date, today=today)
        if it.life_kind == "bill":
            return "Bill reminder", f"1 {noun} is due {when}. {BILL_FOOTER}"
        return "Reminder", f"1 {noun} ({when}). Open the app to see it."
    counts: dict[LifeKind, int] = {}
    has_bill = False
    for it, _st in pairs:
        counts[it.life_kind] = counts.get(it.life_kind, 0) + 1
        if it.life_kind == "bill":
            has_bill = True
    parts = [f"{n} {_kind_noun(k, n)}" for k, n in counts.items()]
    body = ", ".join(parts) + "."
    if has_bill:
        body += f" {BILL_FOOTER}"
    else:
        body += " Open the app to see them."
    return "Home and life", body


def build_life_reminders(
    due_pairs: list[tuple[LifeItem, LifeStage]],
    *,
    now: datetime,
    tz: ZoneInfo,
) -> list[LifeReminder]:
    """Group day-level reminders into ONE morning message, and keep 2h appointment reminders separate."""
    if not due_pairs:
        return []
    local_now = now.astimezone(tz)
    today = local_now.date()

    morning_pairs = [(it, st) for it, st in due_pairs if st.stage != "2h"]
    urgent_pairs = [(it, st) for it, st in due_pairs if st.stage == "2h"]
    reminders: list[LifeReminder] = []

    if morning_pairs:
        member_keys = tuple(st.key for _it, st in morning_pairs)
        has_bill = any(it.life_kind == "bill" for it, _st in morning_pairs)
        plain_lines: list[str] = []
        disc_lines: list[str] = []
        for it, _st in morning_pairs:
            when = plain_due_words(it.due_date, today=today)
            clean_t = strip_sensitive(it.title)
            safe_t = _defang(it.title)
            plain_lines.append(f"- {clean_t} ({when})")
            disc_lines.append(f"- **{safe_t}** ({when})")
        footer_plain = f"\n{BILL_FOOTER}" if has_bill else ""
        plain_text = "Home and life reminders:\n" + "\n".join(plain_lines) + footer_plain
        disc_text = "📌 **Home and life reminders**\n" + "\n".join(disc_lines) + footer_plain + f"\n{OPT_OUT_EN}"
        win_title, win_body = _locked_summary(morning_pairs, today=today)
        win_full_title = "Home and life reminders" if len(morning_pairs) > 1 else strip_sensitive(morning_pairs[0][0].title, 60)
        win_full_body = "\n".join(plain_lines) + (f" {BILL_FOOTER}" if has_bill else "")
        reminders.append(LifeReminder(
            key=f"life:morning:{today.isoformat()}",
            kind="life",
            member_keys=member_keys,
            text=disc_text,
            plain_text=plain_text,
            win_title=win_title,
            win_body=win_body,
            win_full_title=win_full_title,
            win_full_body=win_full_body,
            has_bill=has_bill,
            is_urgent_2h=False,
        ))

    for it, st in urgent_pairs:
        clean_t = strip_sensitive(it.title)
        safe_t = _defang(it.title)
        time_str = it.due_at.astimezone(tz).strftime("%H:%M") if it.due_at else "soon"
        # the clock time, not "in 2 hours": quiet hours or a PC that was off can make this later than planned
        plain_text = f"Today at {time_str}: {clean_t}"
        disc_text = f"⏰ **Today at {time_str}**\n**{safe_t}**\n{OPT_OUT_EN}"
        win_title, win_body = _locked_summary([(it, st)], today=today)
        reminders.append(LifeReminder(
            key=st.key,
            kind="life",
            member_keys=(st.key,),
            text=disc_text,
            plain_text=plain_text,
            win_title=win_title,
            win_body=win_body,
            win_full_title=clean_t,
            win_full_body=f"Today at {time_str}",
            has_bill=False,
            is_urgent_2h=True,
        ))

    return reminders


# ---------- SQLite loader & orchestration ----------

OVERDUE_SHOWN_DAYS = 14


def still_shown(item: LifeItem, *, now: datetime, tz: ZoneInfo) -> bool:
    """Is it worth a line in the box? An appointment goes when its day is over; an unpaid bill, a renewal or a
    parcel stays for two weeks. Something with no date stays until it is done."""
    if not item.due_date:
        return True
    late = (now.astimezone(tz).date() - date.fromisoformat(item.due_date)).days
    return late <= (0 if item.life_kind == "appointment" else OVERDUE_SHOWN_DAYS)


def load_life_items(conn: sqlite3.Connection, *, tz: ZoneInfo, include_inactive: bool = False) -> list[LifeItem]:
    """Load bill/renewal/appointment/pickup items from SQLite."""
    status_sql = "" if include_inactive else "AND i.status = 'active'"
    rows = conn.execute(
        f"""SELECT i.id, i.life_kind, i.title, i.due_at, i.time_known,
                   i.status, i.suspicious, i.snoozed_until, i.evidence_quote,
                   s.name AS source_name, s.kind AS source_kind
            FROM item i
            LEFT JOIN raw_item r ON r.id = i.raw_item_id
            LEFT JOIN source s ON s.id = r.source_id
            WHERE i.life_kind IN ('bill', 'renewal', 'appointment', 'pickup')
              AND i.suspicious = 0 AND COALESCE(s.kind, '') != 'decoy'
              {status_sql}
            ORDER BY COALESCE(i.due_at, '9999-12-31'), i.id"""
    ).fetchall()
    out: list[LifeItem] = []
    for r in rows:
        due_dt = None
        if r["due_at"]:
            try:
                due_dt = datetime.fromisoformat(r["due_at"]).astimezone(tz)
            except ValueError:
                due_dt = None
        due_date_str = due_dt.date().isoformat() if due_dt else ""
        snoozed = None
        if r["snoozed_until"]:
            try:
                snoozed = datetime.fromisoformat(r["snoozed_until"])
            except ValueError:
                snoozed = None
        src_name = str(r["source_name"] or "")
        if src_name.startswith("bank:"):
            src_label = src_name.split(":", 1)[-1]
        elif ":" in src_name:
            src_label = src_name.split(":", 1)[-1]
        else:
            src_label = src_name or ("Added by you" if r["source_kind"] == "manual" else "Mail")
        out.append(LifeItem(
            item_id=int(r["id"]),
            life_kind=r["life_kind"],
            title=str(r["title"] or ""),
            due_date=due_date_str,
            due_at=due_dt,
            time_known=bool(r["time_known"]),
            status=str(r["status"] or "active"),
            suspicious=bool(r["suspicious"]),
            snoozed_until=snoozed,
            source_label=strip_sensitive(src_label, 40),
            evidence_quote=strip_sensitive(str(r["evidence_quote"] or ""), 160),
        ))
    return out


def collect_life_reminders(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    channel_prefix: str = "",
) -> list[LifeReminder]:
    """Return due LifeReminders obeying pause, quiet hours, `life_enabled`, and per-channel dedupe.

    `channel_prefix` is "" for Discord/Home and "win:" for Windows notifications so each channel
    sends a reminder once and records its own key without double-counting the daily limit.
    """
    if repo.is_paused(conn):
        return []
    p_prefs: ProactivePrefs = load_proactive_prefs(conn)
    if not p_prefs.enabled or not p_prefs.kind_enabled("life"):
        return []
    tz = settings.tz
    local_now = now.astimezone(tz)
    if is_quiet_hours(local_now.time(), p_prefs):
        return []

    raw_sent = repo.proactive_sent_keys(conn)
    if channel_prefix:
        sent_keys = {k[len(channel_prefix):] for k in raw_sent if k.startswith(channel_prefix)}
    else:
        sent_keys = {k for k in raw_sent if not k.startswith("win:")}

    items = load_life_items(conn, tz=tz)
    pairs = due_stages(
        items,
        now=now,
        tz=tz,
        sent_keys=sent_keys,
        quiet_start=p_prefs.quiet_start,
        quiet_end=p_prefs.quiet_end,
    )
    return build_life_reminders(pairs, now=now, tz=tz)
