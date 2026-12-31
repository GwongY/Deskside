"""The owner's own choices: which mail to keep or skip, and when the daily routine runs.

Stored as JSON in the `setting` table so they can be changed from Discord without a restart.
Defaults come from Settings (.env). English terms match whole words, Chinese terms match
anywhere, case is ignored, and nothing here ever calls the LLM.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import time

from secretary.config import Settings
from secretary.store import repo

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_ALIASES = {"daily": "mon-sun", "everyday": "mon-sun", "weekdays": "mon-fri", "weekends": "sat-sun"}
MAX_TERMS = 50
MAX_TERM_LEN = 40


# ---------- interests ----------

@dataclass(frozen=True)
class Interests:
    keep: tuple[str, ...] = ()  # always keep mail/items mentioning these, even if they look like promo
    skip: tuple[str, ...] = ()  # never show mail/items mentioning these (unless a keep term also matches)
    # Whole senders, from lessons the owner approved (docs/EXPLAIN_CORRECT_SPEC.md B3). Casefolded names.
    keep_senders: tuple[str, ...] = ()
    skip_senders: tuple[str, ...] = ()


MAX_SENDERS = 50


def _clean_terms(raw: str | list[str]) -> list[str]:
    parts = raw if isinstance(raw, list) else re.split(r"[,，;；\n]", raw)
    out = []
    for p in parts:
        t = re.sub(r"\s+", " ", p).strip().casefold()
        if t and len(t) <= MAX_TERM_LEN and t not in out:
            out.append(t)
    return out


def sender_key(sender: str) -> str:
    """How a sender is stored and compared: trimmed and casefolded (the same key sender muting uses)."""
    return " ".join((sender or "").split()).casefold()


def load_interests(conn: sqlite3.Connection) -> Interests:
    data = json.loads(repo.get_setting(conn, "interests", "{}") or "{}")
    return Interests(keep=tuple(data.get("keep", [])), skip=tuple(data.get("skip", [])),
                     keep_senders=tuple(data.get("keep_senders", [])), skip_senders=tuple(data.get("skip_senders", [])))


def save_interests(conn: sqlite3.Connection, interests: Interests) -> None:
    data: dict[str, list[str]] = {"keep": list(interests.keep), "skip": list(interests.skip)}
    if interests.keep_senders:  # written only when used, so the stored setting of older installs is unchanged
        data["keep_senders"] = list(interests.keep_senders)
    if interests.skip_senders:
        data["skip_senders"] = list(interests.skip_senders)
    repo.set_setting(conn, "interests", json.dumps(data, ensure_ascii=False))


def update_interests(conn: sqlite3.Connection, *, keep: str = "", skip: str = "",
                     remove: str = "") -> Interests:
    """Add keep/skip terms (a term moves if it was in the other list) and remove terms."""
    cur = load_interests(conn)
    k, s = list(cur.keep), list(cur.skip)
    for t in _clean_terms(remove):
        k = [x for x in k if x != t]
        s = [x for x in s if x != t]
    for t in _clean_terms(keep):
        s = [x for x in s if x != t]
        if t not in k:
            k.append(t)
    for t in _clean_terms(skip):
        k = [x for x in k if x != t]
        if t not in s:
            s.append(t)
    new = Interests(keep=tuple(k[:MAX_TERMS]), skip=tuple(s[:MAX_TERMS]),
                    keep_senders=cur.keep_senders, skip_senders=cur.skip_senders)
    save_interests(conn, new)
    return new


def set_sender_rule(conn: sqlite3.Connection, sender: str, rule: str | None) -> Interests:
    """Put one sender on the keep list ('keep'), the skip list ('skip') or on neither (None). A sender is on at
    most one list. The caller checks `can_add_sender` first. Returns the saved lists."""
    key = sender_key(sender)
    cur = load_interests(conn)
    keep = [x for x in cur.keep_senders if x != key]
    skip = [x for x in cur.skip_senders if x != key]
    if key and rule == "keep":
        keep.append(key)
    elif key and rule == "skip":
        skip.append(key)
    new = Interests(keep=cur.keep, skip=cur.skip, keep_senders=tuple(keep[:MAX_SENDERS]),
                    skip_senders=tuple(skip[:MAX_SENDERS]))
    save_interests(conn, new)
    return new


def can_add_sender(conn: sqlite3.Connection, sender: str, rule: str) -> bool:
    """False when the sender list for `rule` already has 50 senders and does not hold this one."""
    cur = load_interests(conn)
    lst = cur.keep_senders if rule == "keep" else cur.skip_senders
    return sender_key(sender) in lst or len(lst) < MAX_SENDERS


_ASCII_ALNUM = re.compile(r"[a-z0-9]")


def term_matches(term: str, low_text: str) -> bool:
    """English terms match whole words ("ai" does not match "said"); Chinese and other non-ASCII
    terms match anywhere, since Chinese has no spaces between words."""
    if not term:
        return False
    if not term.isascii():
        return term in low_text
    left = r"(?<![a-z0-9])" if _ASCII_ALNUM.match(term[0]) else ""
    right = r"(?![a-z0-9])" if _ASCII_ALNUM.match(term[-1]) else ""
    return re.search(left + re.escape(term) + right, low_text) is not None


def first_match(text: str, terms: tuple[str, ...]) -> str | None:
    low = text.casefold()
    return next((t for t in terms if term_matches(t, low)), None)


def interest_verdict(text: str, interests: Interests) -> tuple[str, str] | None:
    """('keep', term) or ('skip', term) when the owner's lists decide; None when they don't.
    Keep wins over skip: missing something wanted is worse than seeing one extra line."""
    if term := first_match(text, interests.keep):
        return "keep", term
    if term := first_match(text, interests.skip):
        return "skip", term
    return None


# ---------- routine ----------

@dataclass(frozen=True)
class Routine:
    digest_time: time
    digest_days: tuple[int, ...]   # 0 = Monday
    window_days: int               # how far ahead the digest looks
    opps_days: tuple[int, ...] = field(default=(0, 3))  # days the digest adds opportunities (Mon, Thu)


def parse_days(text: str) -> tuple[int, ...]:
    """'mon-fri', 'mon,thu', 'daily', 'weekends', 'none' -> sorted weekday numbers."""
    t = text.strip().casefold().replace(" ", "")
    if t in ("none", "never", "off"):
        return ()
    t = _DAY_ALIASES.get(t, t)
    days: set[int] = set()
    for part in t.split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            ia, ib = DAY_NAMES.index(a[:3]), DAY_NAMES.index(b[:3])
            days.update(range(ia, ib + 1) if ia <= ib else [*range(ia, 7), *range(0, ib + 1)])
        else:
            days.add(DAY_NAMES.index(part[:3]))
    return tuple(sorted(days))


def format_days(days: tuple[int, ...]) -> str:
    if not days:
        return "never"
    if days == tuple(range(7)):
        return "every day"
    if days == tuple(range(5)):
        return "Mon–Fri"
    return ", ".join(DAY_NAMES[d].title() for d in days)


def parse_clock(text: str) -> time:
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("time must look like 07:30")
    return time(int(m.group(1)), int(m.group(2)))


def default_routine(settings: Settings) -> Routine:
    return Routine(
        digest_time=settings.digest_time,
        digest_days=tuple(range(5)) if settings.digest_weekdays_only else tuple(range(7)),
        window_days=14,
    )


def load_routine(conn: sqlite3.Connection, settings: Settings) -> Routine:
    base = default_routine(settings)
    data = json.loads(repo.get_setting(conn, "routine", "{}") or "{}")
    return Routine(
        digest_time=parse_clock(data["digest_time"]) if "digest_time" in data else base.digest_time,
        digest_days=tuple(data.get("digest_days", base.digest_days)),
        window_days=int(data.get("window_days", base.window_days)),
        opps_days=tuple(data.get("opps_days", base.opps_days)),
    )


def update_routine(conn: sqlite3.Connection, settings: Settings, *, time_str: str | None = None,
                   days: str | None = None, window: int | None = None,
                   opps_days: str | None = None) -> Routine:
    """Validate everything first, then save; a bad value changes nothing (raises ValueError)."""
    cur = load_routine(conn, settings)
    new_time = parse_clock(time_str) if time_str else cur.digest_time
    try:
        new_days = parse_days(days) if days is not None else cur.digest_days
        new_opps = parse_days(opps_days) if opps_days is not None else cur.opps_days
    except ValueError:
        raise ValueError("days look like mon-fri, mon,thu, daily, weekends or none") from None
    new_window = cur.window_days if window is None else window
    if not 1 <= new_window <= 60:
        raise ValueError("window must be 1 to 60 days")
    new = Routine(digest_time=new_time, digest_days=new_days, window_days=new_window, opps_days=new_opps)
    data = asdict(new)
    data["digest_time"] = new.digest_time.strftime("%H:%M")
    repo.set_setting(conn, "routine", json.dumps(data))
    return new


# ---------- study plan ----------

PREFER_CHOICES = ("morning", "afternoon", "evening")


@dataclass(frozen=True)
class StudyPrefs:
    """How the study-plan scheduler may use the owner's time (docs/STUDY_PLAN_SPEC.md §5)."""
    window_start: time = time(9, 0)
    window_end: time = time(22, 0)
    study_days: tuple[int, ...] = tuple(range(7))
    max_hours_per_day: float = 4.0
    block_minutes: int = 90
    min_block_minutes: int = 30
    gap_minutes: int = 15
    prefer: str = "afternoon"
    finish_buffer_hours: float = 12.0
    skip_public_holidays: bool = False


def _validate_study(p: StudyPrefs) -> None:
    window_min = (p.window_end.hour * 60 + p.window_end.minute) - (p.window_start.hour * 60 + p.window_start.minute)
    if window_min <= 0:
        raise ValueError("the study window must end after it starts")
    if p.window_start.minute % 30 or p.window_end.minute % 30:
        raise ValueError("study window times must be on the hour or half hour")
    if not 30 <= p.block_minutes <= 180 or p.block_minutes % 30:
        raise ValueError("block length must be 30 to 180 minutes, in steps of 30")
    if not 30 <= p.min_block_minutes <= p.block_minutes or p.min_block_minutes % 30:
        raise ValueError("shortest block must be 30 minutes or more, in steps of 30, and not above the block length")
    if window_min < p.block_minutes:
        raise ValueError("the study window is shorter than one block")
    if not 0.5 <= p.max_hours_per_day <= 12:
        raise ValueError("daily study cap must be 0.5 to 12 hours")
    if not 0 <= p.gap_minutes <= 60:
        raise ValueError("gap must be 0 to 60 minutes")
    if p.prefer not in PREFER_CHOICES:
        raise ValueError("preferred time must be morning, afternoon or evening")
    if not 0 <= p.finish_buffer_hours <= 72:
        raise ValueError("finish buffer must be 0 to 72 hours")


def _study_to_json(p: StudyPrefs) -> str:
    data = asdict(p)
    data["window_start"] = p.window_start.strftime("%H:%M")
    data["window_end"] = p.window_end.strftime("%H:%M")
    data["study_days"] = list(p.study_days)
    return json.dumps(data)


def load_study_prefs(conn: sqlite3.Connection) -> StudyPrefs:
    data = json.loads(repo.get_setting(conn, "study_prefs", "{}") or "{}")
    base = StudyPrefs()
    try:
        p = StudyPrefs(
            window_start=parse_clock(data["window_start"]) if "window_start" in data else base.window_start,
            window_end=parse_clock(data["window_end"]) if "window_end" in data else base.window_end,
            study_days=tuple(int(d) for d in data.get("study_days", base.study_days)),
            max_hours_per_day=float(data.get("max_hours_per_day", base.max_hours_per_day)),
            block_minutes=int(data.get("block_minutes", base.block_minutes)),
            min_block_minutes=int(data.get("min_block_minutes", base.min_block_minutes)),
            gap_minutes=int(data.get("gap_minutes", base.gap_minutes)),
            prefer=str(data.get("prefer", base.prefer)),
            finish_buffer_hours=float(data.get("finish_buffer_hours", base.finish_buffer_hours)),
            skip_public_holidays=bool(data.get("skip_public_holidays", base.skip_public_holidays)),
        )
        _validate_study(p)
        return p
    except (ValueError, TypeError, KeyError):
        return base  # a damaged setting must not break planning


def update_study_prefs(conn: sqlite3.Connection, *, window_start: str | None = None,
                       window_end: str | None = None, days: str | None = None,
                       max_hours_per_day: float | None = None, block_minutes: int | None = None,
                       gap_minutes: int | None = None, prefer: str | None = None,
                       finish_buffer_hours: float | None = None,
                       skip_public_holidays: bool | None = None) -> StudyPrefs:
    """Validate everything first, then save; a bad value changes nothing (raises ValueError)."""
    cur = load_study_prefs(conn)
    try:
        new_days = parse_days(days) if days is not None else cur.study_days
    except ValueError:
        raise ValueError("days look like mon-fri, mon,thu, daily, weekends or none") from None
    new = StudyPrefs(
        window_start=parse_clock(window_start) if window_start else cur.window_start,
        window_end=parse_clock(window_end) if window_end else cur.window_end,
        study_days=new_days,
        max_hours_per_day=cur.max_hours_per_day if max_hours_per_day is None else float(max_hours_per_day),
        block_minutes=cur.block_minutes if block_minutes is None else int(block_minutes),
        min_block_minutes=min(cur.min_block_minutes,
                              cur.block_minutes if block_minutes is None else int(block_minutes)),
        gap_minutes=cur.gap_minutes if gap_minutes is None else int(gap_minutes),
        prefer=(prefer or cur.prefer).strip().casefold(),
        finish_buffer_hours=cur.finish_buffer_hours if finish_buffer_hours is None else float(finish_buffer_hours),
        skip_public_holidays=cur.skip_public_holidays if skip_public_holidays is None else bool(skip_public_holidays),
    )
    _validate_study(new)
    repo.set_setting(conn, "study_prefs", _study_to_json(new))
    return new


def describe_study_prefs(p: StudyPrefs) -> str:
    return (f"Study {p.window_start:%H:%M}–{p.window_end:%H:%M} on {format_days(p.study_days)}, "
            f"at most {p.max_hours_per_day:g} h a day, {p.block_minutes}-minute blocks, "
            f"{p.prefer} first, finish {p.finish_buffer_hours:g} h before each deadline.")


# ---------- proactive messages ----------

PROACTIVE_KINDS = ("start", "gap", "missed", "updates", "clash", "event", "life", "mail", "urgent")
PROACTIVE_SETTING = "proactive_prefs"


@dataclass(frozen=True)
class ProactivePrefs:
    """When and which proactive messages may be sent (on by default, at most 2/day, quiet 22:00-08:00)."""
    enabled: bool = True
    start_enabled: bool = True
    gap_enabled: bool = True
    missed_enabled: bool = True
    updates_enabled: bool = True
    clash_enabled: bool = True  # two things in the calendar overlap
    event_enabled: bool = True  # a reminder half an hour before an event made in this app
    life_enabled: bool = True   # bill, renewal, appointment and pickup reminders
    mail_enabled: bool = True   # important new emails / extracted items
    urgent_enabled: bool = True  # urgent 48h deadlines and moved deadlines
    win_notify_enabled: bool = True  # Windows notifications without Discord
    win_notify_show_titles: bool = False  # locked-screen safe: counts only by default
    daily_limit: int = 2
    quiet_start: time = time(22, 0)
    quiet_end: time = time(8, 0)

    def kind_enabled(self, kind: str) -> bool:
        if not self.enabled:
            return False
        attr = f"{kind}_enabled"
        return bool(getattr(self, attr, True))


def _validate_proactive(p: ProactivePrefs) -> None:
    if isinstance(p.daily_limit, bool) or not 0 <= int(p.daily_limit) <= 20:
        raise ValueError("daily limit must be a whole number from 0 to 20")


def _proactive_to_json(p: ProactivePrefs) -> str:
    return json.dumps({
        "enabled": bool(p.enabled),
        "start_enabled": bool(p.start_enabled),
        "gap_enabled": bool(p.gap_enabled),
        "missed_enabled": bool(p.missed_enabled),
        "updates_enabled": bool(p.updates_enabled),
        "clash_enabled": bool(p.clash_enabled),
        "event_enabled": bool(p.event_enabled),
        "life_enabled": bool(p.life_enabled),
        "mail_enabled": bool(p.mail_enabled),
        "urgent_enabled": bool(p.urgent_enabled),
        "win_notify_enabled": bool(p.win_notify_enabled),
        "win_notify_show_titles": bool(p.win_notify_show_titles),
        "daily_limit": int(p.daily_limit),
        "quiet_start": p.quiet_start.strftime("%H:%M"),
        "quiet_end": p.quiet_end.strftime("%H:%M"),
    })


def load_proactive_prefs(conn: sqlite3.Connection) -> ProactivePrefs:
    base = ProactivePrefs()
    raw = repo.get_setting(conn, PROACTIVE_SETTING, "{}") or "{}"
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return base
        p = ProactivePrefs(
            enabled=bool(data.get("enabled", base.enabled)),
            start_enabled=bool(data.get("start_enabled", base.start_enabled)),
            gap_enabled=bool(data.get("gap_enabled", base.gap_enabled)),
            missed_enabled=bool(data.get("missed_enabled", base.missed_enabled)),
            updates_enabled=bool(data.get("updates_enabled", base.updates_enabled)),
            clash_enabled=bool(data.get("clash_enabled", base.clash_enabled)),
            event_enabled=bool(data.get("event_enabled", base.event_enabled)),
            life_enabled=bool(data.get("life_enabled", base.life_enabled)),
            mail_enabled=bool(data.get("mail_enabled", base.mail_enabled)),
            urgent_enabled=bool(data.get("urgent_enabled", base.urgent_enabled)),
            win_notify_enabled=bool(data.get("win_notify_enabled", base.win_notify_enabled)),
            win_notify_show_titles=bool(data.get("win_notify_show_titles", base.win_notify_show_titles)),
            daily_limit=int(data.get("daily_limit", base.daily_limit)),
            quiet_start=parse_clock(data["quiet_start"]) if "quiet_start" in data else base.quiet_start,
            quiet_end=parse_clock(data["quiet_end"]) if "quiet_end" in data else base.quiet_end,
        )
        _validate_proactive(p)
        return p
    except (ValueError, TypeError, KeyError):
        return base


def update_proactive_prefs(conn: sqlite3.Connection, *, enabled: bool | None = None,
                           start_enabled: bool | None = None, gap_enabled: bool | None = None,
                           missed_enabled: bool | None = None, updates_enabled: bool | None = None,
                           clash_enabled: bool | None = None, event_enabled: bool | None = None,
                           life_enabled: bool | None = None,
                           mail_enabled: bool | None = None,
                           urgent_enabled: bool | None = None,
                           win_notify_enabled: bool | None = None,
                           win_notify_show_titles: bool | None = None,
                           daily_limit: int | None = None, quiet_start: str | None = None,
                           quiet_end: str | None = None) -> ProactivePrefs:
    if isinstance(daily_limit, bool):
        raise ValueError("daily_limit must be an integer from 0 to 20")
    cur = load_proactive_prefs(conn)
    new = ProactivePrefs(
        enabled=cur.enabled if enabled is None else bool(enabled),
        start_enabled=cur.start_enabled if start_enabled is None else bool(start_enabled),
        gap_enabled=cur.gap_enabled if gap_enabled is None else bool(gap_enabled),
        missed_enabled=cur.missed_enabled if missed_enabled is None else bool(missed_enabled),
        updates_enabled=cur.updates_enabled if updates_enabled is None else bool(updates_enabled),
        clash_enabled=cur.clash_enabled if clash_enabled is None else bool(clash_enabled),
        event_enabled=cur.event_enabled if event_enabled is None else bool(event_enabled),
        life_enabled=cur.life_enabled if life_enabled is None else bool(life_enabled),
        mail_enabled=cur.mail_enabled if mail_enabled is None else bool(mail_enabled),
        urgent_enabled=cur.urgent_enabled if urgent_enabled is None else bool(urgent_enabled),
        win_notify_enabled=cur.win_notify_enabled if win_notify_enabled is None else bool(win_notify_enabled),
        win_notify_show_titles=cur.win_notify_show_titles if win_notify_show_titles is None else bool(win_notify_show_titles),
        daily_limit=cur.daily_limit if daily_limit is None else int(daily_limit),
        quiet_start=parse_clock(quiet_start) if quiet_start else cur.quiet_start,
        quiet_end=parse_clock(quiet_end) if quiet_end else cur.quiet_end,
    )
    _validate_proactive(new)
    repo.set_setting(conn, PROACTIVE_SETTING, _proactive_to_json(new))
    return new


def is_quiet_hours(local_time: time, prefs: ProactivePrefs) -> bool:
    """True if `local_time` falls inside [quiet_start, quiet_end). Handles windows crossing midnight."""
    qs, qe = prefs.quiet_start, prefs.quiet_end
    if qs == qe:
        return False
    if qs > qe:
        return local_time >= qs or local_time < qe
    return qs <= local_time < qe


def describe_proactive_prefs(p: ProactivePrefs) -> str:
    state = "on" if p.enabled else "off"
    kinds = [name for name, on in (("start", p.start_enabled), ("gap", p.gap_enabled),
                                   ("missed", p.missed_enabled), ("updates", p.updates_enabled),
                                   ("clash", p.clash_enabled), ("event", p.event_enabled),
                                   ("life", p.life_enabled), ("mail", p.mail_enabled),
                                   ("urgent", p.urgent_enabled)) if on]
    kind_text = ", ".join(kinds) if kinds else "none"
    return (f"Proactive messages: {state}, at most {p.daily_limit} a day, quiet "
            f"{p.quiet_start:%H:%M}–{p.quiet_end:%H:%M}, kinds: {kind_text}.")
