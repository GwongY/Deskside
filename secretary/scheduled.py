"""Scheduled tasks: at a set time, say something or look something up. They only read and remind.

A task runs in a chat service of its own that has no approval broker, no browser, no apps and no network, and only the
reading answers below are allowed. Whatever would change something, send something or need a yes ends the run with a line
that says so. So nothing a page or a mail says can turn a scheduled task into an action while the owner is away.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from secretary.store import repo

MOST = 20
LONGEST = 300
LATE = timedelta(hours=12)  # the PC was off: still worth saying
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_ZH_DAYS = "一二三四五六日"
# Answers that only read what is saved on this PC. Everything else is refused, also what is added to the chat later.
READS = frozenset({"read_deadlines", "calendar", "search_memory", "list_opportunities", "show_digest", "show_opportunity", "show_grades",
                   "show_timeline", "show_skipped", "ask_notes", "show_plan"})
LOOKS = frozenset({"search", "read", "finish"})  # the tools of an open question: what is saved here, nothing else
NEEDS_YOU = {False: "I did not do this by myself: a scheduled task only reads and reminds. Ask me in the chat to do it with you.",
             True: "呢樣我冇自己做：定時工作淨係會睇嘢同提你。想做嘅話，喺對話度叫我同你一齊做。"}


@dataclass(frozen=True)
class Task:
    id: int
    text: str
    kind: str
    at: str
    days: tuple[int, ...]
    status: str
    next_at: datetime | None
    last_run: str | None
    last_text: str

    def when(self, *, zh: bool = False) -> str:
        if len(self.days) == 7:
            return f"每日 {self.at}" if zh else f"Every day at {self.at}"
        if zh:
            return "逢星期" + "、".join(_ZH_DAYS[d] for d in self.days) + f" {self.at}"
        names = "weekday" if self.days == (0, 1, 2, 3, 4) else ", ".join(DAYS[d] for d in self.days)
        return f"Every {names} at {self.at}"

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "kind": self.kind, "at": self.at, "days": list(self.days), "status": self.status,
                "when": self.when(), "next_at": self.next_at.isoformat() if self.next_at else None, "last_run": self.last_run,
                "last_text": self.last_text}


def _row(r: sqlite3.Row) -> Task:
    return Task(int(r["id"]), r["text"], r["kind"], r["at"], tuple(int(d) for d in r["days"].split(",")), r["status"],
                datetime.fromisoformat(r["next_at"]) if r["next_at"] else None, r["last_run"], r["last_text"])


def tasks(conn: sqlite3.Connection) -> list[Task]:
    return [_row(r) for r in conn.execute("SELECT * FROM scheduled_task ORDER BY at, id")]


def next_time(at: str, days: tuple[int, ...], after: datetime) -> datetime:
    """The first such time after `after`, on the owner's clock (`after` is local)."""
    hour, minute = (int(x) for x in at.split(":"))
    for n in range(8):
        day = (after + timedelta(days=n)).date()
        when = datetime.combine(day, time(hour, minute), tzinfo=after.tzinfo)
        if day.weekday() in days and when > after:
            return when
    raise ValueError("Choose at least one day.")


def _checked(text: str, kind: str, at: str, days: Any) -> tuple[str, tuple[int, ...]]:
    from secretary.safety import personal_detail

    clean = " ".join((text or "").split())
    if not clean:
        raise ValueError("Write what I should do.")
    if len(clean) > LONGEST:
        raise ValueError(f"Keep it under {LONGEST} characters.")
    if personal_detail.contains_hkid_pattern(clean):
        raise ValueError("Leave ID numbers out of it.")
    if kind not in ("remind", "ask"):
        raise ValueError("Choose Remind me or Look it up.")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at or ""):
        raise ValueError("Give a time such as 08:30.")
    try:
        chosen = tuple(sorted({int(d) for d in days}))
    except (TypeError, ValueError):
        chosen = ()
    if not chosen or chosen[0] < 0 or chosen[-1] > 6:
        raise ValueError("Choose at least one day.")
    return clean, chosen


def save(conn: sqlite3.Connection, *, text: str, kind: str, at: str, days: Any, now: datetime, task_id: int | None = None) -> int:
    """`now` is local time."""
    clean, chosen = _checked(text, kind, at, days)
    nxt, joined = repo.utc_iso(next_time(at, chosen, now)), ",".join(map(str, chosen))
    if task_id is None:
        if len(tasks(conn)) >= MOST:
            raise ValueError(f"That is the most I keep ({MOST}). Delete one first.")
        task_id = int(conn.execute("INSERT INTO scheduled_task(created_at, text, kind, at, days, next_at) VALUES (?, ?, ?, ?, ?, ?)",
                                   (repo.utc_iso(now), clean, kind, at, joined, nxt)).lastrowid or 0)
    elif not conn.execute("UPDATE scheduled_task SET text = ?, kind = ?, at = ?, days = ?, next_at = ? WHERE id = ?",
                          (clean, kind, at, joined, nxt, task_id)).rowcount:
        raise ValueError("That task is gone.")
    repo.audit(conn, "owner", "scheduled_task_save", {"id": task_id, "kind": kind}, now=now)
    return task_id


def pause(conn: sqlite3.Connection, task_id: int, paused: bool, *, now: datetime) -> bool:
    row = conn.execute("SELECT * FROM scheduled_task WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return False
    t = _row(row)
    conn.execute("UPDATE scheduled_task SET status = ?, next_at = ? WHERE id = ?",
                 ("paused" if paused else "active", repo.utc_iso(next_time(t.at, t.days, now)), task_id))
    repo.audit(conn, "owner", "scheduled_task_pause", {"id": task_id, "paused": paused}, now=now)
    return True


def delete(conn: sqlite3.Connection, task_id: int, *, now: datetime) -> bool:
    n = conn.execute("DELETE FROM scheduled_task WHERE id = ?", (task_id,)).rowcount
    repo.audit(conn, "owner", "scheduled_task_delete", {"id": task_id}, now=now)
    return n > 0


# ---- running ----

def look_up(db_path: Any, settings: Any, llm: Any, text: str) -> str:
    """The answer to a reading question, or the line that says the owner is needed. Every database opened in here refuses
    to be written to, whatever the answer tries (store/db.READ_ONLY)."""
    from secretary.store import db

    zh = bool(re.search(r"[㐀-鿿]", text))
    mark = db.READ_ONLY.set(True)
    try:
        return _read(db_path, settings.model_copy(), llm, text) or NEEDS_YOU[zh]
    except sqlite3.OperationalError as exc:
        if "readonly" in str(exc):
            return NEEDS_YOU[zh]
        raise
    finally:
        db.READ_ONLY.reset(mark)


def _read(db_path: Any, settings: Any, llm: Any, text: str) -> str:
    from secretary.chat.intents import GeneralHelpIntent
    from secretary.chat.service import UnifiedChatService

    svc = UnifiedChatService(db_path, settings, llm=llm, allow_network=False)
    svc._talks = []  # it goes on from nothing the owner said
    envelope = asyncio.run(svc.parse_intent(text, via="button"))
    parsed = envelope.parsed
    if isinstance(parsed, GeneralHelpIntent) and envelope.confidence < 1.0 and parsed.topic == "general":
        from secretary.agent_loop.runner import run_agent_loop

        ctx = svc._build_loop_context(text, via="button", unattended=True)
        ctx.browser_steps, ctx.desktop_surface, ctx.point_fn, ctx.computer_use = None, None, None, False
        ctx.allowed_tools = LOOKS
        res = run_agent_loop(text, ctx, computer_use=False, max_seconds=90, answer_on_stop=True)
        return str(res.answer or "")[:2000] if res.status == "done" else ""
    if parsed.intent not in READS:
        return ""
    out = svc._execute_safe_sync(parsed)
    return "" if out.offer else in_words(out)


def in_words(out: Any) -> str:
    """The summary, with the lines of its list: a notification and the chat show no card."""
    lines = [f"- {x.get('title')}" + (f" ({str(x.get('due_at'))[:10]})" if x.get("due_at") else "")
             for x in (out.card_payload or {}).get("items", [])[:10] if isinstance(x, dict) and x.get("title")]
    said = str(out.summary_text or "").strip()
    return "\n".join([said, *(ln for ln in lines if ln[2:40] not in said)])[:2000]


def run_due(open_db: Callable[[], sqlite3.Connection], look: Callable[[str], str], tell: Callable[[Task, str], None], *, now: datetime) -> int:
    """Run what is due. Each task is claimed first, so the app and the background part never run the same one twice."""
    from secretary.chat import threads

    done = 0
    conn = open_db()
    try:
        if repo.is_paused(conn):
            return 0
        due = [t for t in tasks(conn) if t.status == "active" and t.next_at is not None and t.next_at <= now]
        for t in due:
            assert t.next_at is not None
            claimed = conn.execute("UPDATE scheduled_task SET next_at = ? WHERE id = ? AND next_at = ? AND status = 'active'",
                                   (repo.utc_iso(next_time(t.at, t.days, now)), t.id, repo.utc_iso(t.next_at))).rowcount
            conn.commit()
            if not claimed or now - t.next_at > LATE:
                continue
            try:
                said = t.text if t.kind == "remind" else look(t.text)
            except Exception:  # noqa: BLE001 - tried again at its next time
                said = "I could not look this up just now. The AI or the saved data did not answer."
            conn.execute("UPDATE scheduled_task SET last_run = ?, last_text = ?, runs = runs + 1 WHERE id = ?", (repo.utc_iso(now), said[:2000], t.id))
            title = f"{t.when()}: {t.text}" if t.kind == "ask" else t.when()
            threads.save(conn, threads.new_key(), title, said, now=now, via="scheduled")
            repo.audit(conn, "agent", "scheduled_task_run", {"id": t.id, "kind": t.kind}, now=now)
            try:
                tell(t, said)
            except Exception:  # noqa: BLE001 - it is in the chat even when Windows shows nothing
                pass
            done += 1
        return done
    finally:
        conn.close()


def windows_tell(open_db: Callable[[], sqlite3.Connection]) -> Callable[[Task, str], None]:
    """A Windows notification; its words only when the owner allows titles on the lock screen."""
    def tell(task: Task, said: str) -> None:
        from secretary.prefs import load_proactive_prefs
        from secretary.win_notify import WindowsReminderNotifier

        conn = open_db()
        try:
            prefs = load_proactive_prefs(conn)
        finally:
            conn.close()
        if prefs.enabled and prefs.win_notify_enabled:
            body = said[:200] if prefs.win_notify_show_titles else "A scheduled task is ready. Click to read it."
            WindowsReminderNotifier().send(tag=f"task{task.id}", title="Scheduled task", body=body)
    return tell


# ---- "every morning at eight tell me what is due" ----

_REPEATS = re.compile(r"\b(?:every|each|daily|weekly|weekdays)\b|每|逢|日日|朝朝|晚晚", re.I)
_PART_OF_DAY = re.compile(r"\b(?:morning|noon|afternoon|evening|night|weekdays)\b|朝|晏晝|下晝|夜|晚|收工|放學", re.I)


_SYSTEM = (
    "A person writes to their assistant. Is it an order to do something BY ITSELF again and again at a set time? Write: kind | time | days | what\n"
    "kind: tell, when the assistant must look something up each time. remind, when it only has to say the thing.\n"
    "time: 24 hours. Without a clock time: morning 08:00, afternoon 13:00, evening or night 20:00.\n"
    "days: only the days they said, such as Mon or Mon Wed. every day is daily. Monday to Friday is weekdays.\n"
    "what: the thing in their own words, without the time and the days.\n"
    "Write none for a question about now, for one single reminder, and for something they do or attend themselves each week, "
    "which belongs in a calendar."
)
_SHOTS = (
    ("every evening at 9 tell me tomorrow's classes", "tell | 21:00 | daily | tomorrow's classes"),
    ("yoga every Wednesday at 7pm", "none"), ("逢星期二晚八點提我倒垃圾", "remind | 20:00 | Tue | 倒垃圾"),
    ("each Monday and Thursday at 6:30am remind me to water the plants", "remind | 06:30 | Mon Thu | water the plants"),
    ("am I free every Thursday night", "none"), ("weekdays at noon show me new mail", "tell | 12:00 | weekdays | new mail"),
    ("每朝七點半話我知今日有咩做", "tell | 07:30 | daily | 今日有咩做"), ("我逢星期五下晝要開會", "none"),
    ("which shops open every morning", "none"), ("逢星期六朝早講我知有咩新機會", "tell | 08:00 | Sat | 有咩新機會"),
    ("remind me tonight to lock the door", "none"), ("逢星期四下晝三點提我寫報告", "remind | 15:00 | Thu | 寫報告"),
)


_DAY = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:s|nes|rs|ur|urs)?(?:day)?s?\b|(?:星期|禮拜|週|周)([一二三四五六日天])", re.I)


def _said_days(text: str) -> list[int]:
    """The weekdays he wrote out; [] for none, and for "Monday to Friday", which the model reads."""
    found = list(_DAY.finditer(text))
    if any(re.fullmatch(r"\s*(?:to|until|till|through|-|–|至|到)\s*", text[a.end():b.start()], re.I) for a, b in zip(found, found[1:], strict=False)):
        return []
    en = [d[:3].casefold() for d in DAYS]
    return sorted({en.index(m.group(1).casefold()) if m.group(1) else _ZH_DAYS.index(m.group(2).replace("天", "日")) for m in found})


def asked_for(llm: Any, text: str) -> dict[str, Any] | None:
    """What to schedule, when the message asks for that. The clock time and the days in his own words win over the model's."""
    from secretary.chat.said_time import said_time

    if llm is None or not text or len(text) > 400 or not _REPEATS.search(text) or not (said_time(text) or _PART_OF_DAY.search(text)):
        return None  # only what repeats at a time of day is worth the model's look
    ask = getattr(llm, "short_reply", None)
    if not callable(ask):
        return None
    turns = [{"role": "system", "content": _SYSTEM}]
    for said, answer in _SHOTS:
        turns += [{"role": "user", "content": f"The message: {said}"}, {"role": "assistant", "content": f"Task: **{answer}**"}]
    turns.append({"role": "user", "content": f"The message: {text}"})
    try:
        reply, _sure = ask(messages=turns, step="scheduled_task", begin="Task: **", max_tokens=120)
    except Exception:  # noqa: BLE001 - read as an ordinary message
        return None
    parts = [x.strip("* ") for x in str(reply).split("|", 3)]
    if len(parts) != 4 or parts[0] not in ("tell", "remind"):
        return None
    clock = said_time(text)
    days = {"daily": list(range(7)), "weekdays": list(range(5))}.get(parts[2].casefold()) or [
        i for i, d in enumerate(DAYS) if d[:3].casefold() in {w[:3].casefold() for w in re.split(r"[\s,]+", parts[2])}]
    got = {"text": parts[3], "kind": "ask" if parts[0] == "tell" else "remind", "at": f"{clock:%H:%M}" if clock else parts[1],
           "days": _said_days(text) or days}
    try:
        _checked(**got)
    except ValueError:
        return None
    return got
