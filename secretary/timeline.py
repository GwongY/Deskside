"""'What I did': one plain line per thing the agent or the owner did (docs/TRUST_UPGRADES_SPEC.md U2).

Built in code from `audit`, `action`, `item_revision`, `item`, `raw_item.filtered_reason` and `run_log`
counts. No model writes a line and no prompt is read: model use shows only as a number of calls per hour.

Every line is marked Agent or You. Message titles, sender names and quotes are untrusted, so each event
carries `text` (shown with textContent on the dashboard) and `safe` (the same sentence with those parts
passed through `messages.esc`, for Discord). The API sends only `text`.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from secretary import requestlog, undo, user_kind
from secretary.bot import messages
from secretary.store import repo

MAX_EVENTS = 400
_ITEM_TYPE_WORD = {"deadline": "a deadline", "event": "an event", "mark": "a mark",
                   "announcement": "an announcement", "opportunity": "an opportunity", "noise": "not important"}
_ACTION_PHRASE = {
    "export_ics": "calendar file for #{item_id}", "draft_email": "question email draft for #{item_id}",
    "stage_draft": "question email draft for #{item_id}", "scout_url": "link check",
    "export_study_plan": "study plan calendar file", "fill_form": "filled PDF form",
    "send_email": "email about #{item_id}", "create_draft": "bank query draft",
}
# events the page would only repeat (the action's own audit row says it) or that are noise
_SKIP_ACTION_KINDS = frozenset({"export_my_data", "forget_data"})
_SCOPE_PHRASE = {"item": "an item", "source": "everything from one sender or source", "contact": "a contact",
                 "personal_detail": "a personal detail", "notes_index": "your notes index"}


@dataclass
class Event:
    ts: datetime
    who: str  # "agent" | "you"
    kind: str
    text: str
    safe: str
    audit_id: int | None = None
    request_id: int | None = None
    undo_id: int | None = None
    why_not: str | None = None  # why there is no Undo button ("the email was sent")

    def as_api(self, tz: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"ts": self.ts.isoformat(timespec="seconds"),
                               "time": self.ts.astimezone(tz).strftime("%H:%M"),
                               "who": self.who, "kind": self.kind, "text": self.text}
        if self.undo_id is not None:
            out["undo_id"] = self.undo_id
        elif self.why_not:
            out["undo_note"] = "Can't be undone: " + self.why_not
        return out


def _mk(ts: datetime, who: str, kind: str, template: str, **parts: Any) -> Event:
    raw = {k: str(v) for k, v in parts.items()}
    return Event(ts, who, kind, template.format(**raw), template.format(**{k: messages.esc(v) for k, v in raw.items()}))


def _utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(timezone.utc)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _short_day(iso_date: str | None) -> str:
    try:
        d = date.fromisoformat(str(iso_date))
    except ValueError:
        return "an earlier date"
    return f"{d.day} {d:%b}"


class _Items:
    """Small cache of 'what is item #N' for the lines that name one."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.cache: dict[int, dict[str, Any] | None] = {}

    def get(self, item_id: Any) -> dict[str, Any] | None:
        if not isinstance(item_id, int) or isinstance(item_id, bool):
            return None
        if item_id not in self.cache:
            row = repo.item_with_source(self.conn, item_id)
            if row is None:
                self.cache[item_id] = None
            else:
                label, group = repo.source_display_label(row["kind"], row["source_name"])
                self.cache[item_id] = {"title": row["title"], "course": row["course"], "label": label,
                                       "group": group, "sender": (label[len("Email from "):]
                                                                   if group == "email" else "")}
        return self.cache[item_id]

    def mail_title(self, raw_item_id: Any) -> str:
        """Subject of a stored message ('an email' when it is gone). Untrusted: callers escape it for Discord."""
        if not isinstance(raw_item_id, int) or isinstance(raw_item_id, bool):
            return "an email"
        row = self.conn.execute("SELECT title FROM raw_item WHERE id = ?", (raw_item_id,)).fetchone()
        return (str(row["title"])[:80] or "an email") if row else "an email"

    def name(self, item_id: Any) -> str:
        it = self.get(item_id)
        if it is None:
            return f"#{item_id}"
        return f"{it['course'] + ' ' if it['course'] and it['course'] not in it['title'] else ''}{it['title']}"


def _from_phrase(info: dict[str, Any]) -> tuple[str, dict[str, str]]:
    if info["group"] == "email":
        return "from an email by {sender}", {"sender": info["sender"] or "an unknown sender"}
    if info["group"] == "timetable":
        return "from your timetable", {}
    return "from {label}", {"label": info["label"]}


def _audit_events(conn: sqlite3.Connection, since: datetime, items: _Items) -> list[Event]:
    out: list[Event] = []
    mark, prev = 0, (None, None)

    def tag() -> None:  # the events the previous audit row produced carry its id and the request behind it
        for e in out[mark:]:
            e.audit_id, e.request_id = prev

    for r in conn.execute("SELECT * FROM audit WHERE ts >= ? ORDER BY id", (repo.utc_iso(since),)):
        tag()
        mark = len(out)
        try:
            d = json.loads(r["detail"] or "{}")
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        prev = (int(r["id"]), d.get("request_id") if isinstance(d.get("request_id"), int) else None)
        ts, ev, actor = _utc(r["ts"]), r["event"], r["actor"]
        n = d.get("item_id")
        if ev == "ingest":
            if d.get("paused"):
                out.append(_mk(ts, "agent", ev, "Agent did not collect because you paused it"))
                continue
            new, found = int(d.get("new") or 0), int(d.get("items") or 0)
            skipped = int(d.get("filtered") or 0) + int(d.get("triaged_out") or 0)
            errors = int(d.get("errors") or 0)
            if not (new or found or errors):
                continue
            text = f"Agent read {_plural(new, 'new message')}"
            if skipped:
                text += f" ({skipped} skipped as promotions or not relevant)"
            if found:
                text += f" and found {_plural(found, 'item')}"
            if errors:
                text += f"; {_plural(errors, 'message')} could not be read"
            out.append(_mk(ts, "agent", ev, text))
        elif ev == "opportunity_cards":
            if int(d.get("count") or 0):
                out.append(_mk(ts, "agent", ev, f"Agent made {_plural(int(d['count']), 'opportunity card')}"))
        elif ev in ("gmail_error", "cdp_error"):
            what = "your mail" if ev == "gmail_error" else "your course pages"
            out.append(_mk(ts, "agent", ev, "Agent could not read " + what + " ({err})", err=d.get("error", "error")))
        elif ev == "watch_changed":
            out.append(_mk(ts, "agent", ev, ("Agent started watch #{wid} on {site}" if d.get("first") else
                                             "Agent saw a change on {site} (watch #{wid})"),
                           wid=d.get("watch_id", "?"), site=d.get("site", "a site")))
        elif ev == "pc_change":
            word = {"new_folder": "made a folder", "rename": "renamed a file", "move": "moved a file", "copy": "copied a file",
                    "close_program": "closed a program"}.get(str(d.get("action")), "changed a file")
            out.append(_mk(ts, "you", ev, f"You {word} on this PC"))
        elif ev == "calendar_change":
            word = {"add": "added", "remove": "removed"}.get(str(d.get("action")), "changed")
            out.append(_mk(ts, "you", ev, f"You {word} an event in your calendar"))
        elif ev in ("calendar_import", "calendar_connected", "calendar_source_removed"):
            word = {"calendar_import": "imported", "calendar_connected": "connected"}.get(ev, "removed")
            out.append(_mk(ts, "you", ev, f"You {word} a calendar"))
        elif ev == "reminder_added":
            out.append(_mk(ts, "owner", ev, "You added reminder #{iid}", iid=d.get("item_id", "?")))
        elif ev == "polyu_sso_resumed":
            out.append(_mk(ts, "agent", ev, "Agent pressed PolyU's Login to resume your sign-in on {site}" +
                           (" (PolyU then asked for your password, so it stopped)" if d.get("password_page") else ""),
                           site=d.get("site", "a PolyU site")))
        elif ev == "session_expired":
            out.append(_mk(ts, "agent", ev, "Agent needs you to sign in again to {src}", src=d.get("source", "a course site")))
        elif ev == "extract_error":
            out.append(_mk(ts, "agent", ev, "Agent could not read one message and will try again"))
        elif ev.endswith("_error") and actor == "collector" and ev != "triage_error":
            out.append(_mk(ts, "agent", ev, "Agent hit an error collecting from {src} ({err})",
                           src=ev[: -len("_error")], err=d.get("error", "error")))
        elif ev == "authority_conflict_with_lms":
            out.append(_mk(ts, "agent", ev, "Agent noticed that {a} disagrees with the course page about {b}",
                           a=items.name(d.get("new_item_id")), b=items.name(d.get("lms_item_id"))))
        elif ev == "mail_warning":
            what = items.mail_title(d.get("raw_item_id"))
            if d.get("high"):
                out.append(_mk(ts, "agent", ev, "Agent held back an email as possible phishing: {x}", x=what))
            else:
                out.append(_mk(ts, "agent", ev, "Agent noted something to be careful about in an email: {x}", x=what))
        elif ev == "mail_warning_dismissed":
            out.append(_mk(ts, "you", ev, "You said a warned email is fine: {x}", x=items.mail_title(d.get("raw_item_id"))))
        elif ev == "mail_warning_kept":
            out.append(_mk(ts, "you", ev, "You kept a held message hidden: {x}", x=items.mail_title(d.get("raw_item_id"))))
        elif ev == "submitted_closed":
            out.append(_mk(ts, "agent", ev, "Agent closed {x} you already submitted",
                           x=_plural(int(d.get("items") or 0), "deadline")))
        elif ev == "site_add":
            out.append(_mk(ts, "you", ev, "You added a site to read ({host})", host=d.get("host", "?")))
        elif ev == "site_enabled":
            out.append(_mk(ts, "you", ev, "You turned site #{n} " + ("on" if d.get("enabled") else "off"),
                           n=d.get("site_id", "?")))
        elif ev == "site_edit":
            fields = ", ".join(str(f).replace("_", " ") for f in (d.get("fields") or [])[:8]) or "settings"
            text = "You changed site #{n} ({f})"
            if d.get("new_hosts"):
                text += "; new hosts: {h}"
            out.append(_mk(ts, "you", ev, text, n=d.get("site_id", "?"), f=fields,
                           h=", ".join(str(h) for h in (d.get("new_hosts") or [])[:10])))
        elif ev == "site_remove":
            out.append(_mk(ts, "you", ev, "You removed site #{n} ({host})", n=d.get("site_id", "?"),
                           host=d.get("host", "?")))
        elif ev == "site_run":
            hosts = ", ".join(str(h) for h in (d.get("hosts") or [])[:10]) or "none"
            extra = " (page limit reached)" if d.get("budget_reached") else (
                " (time limit reached)" if d.get("time_limit_hit") else "")
            out.append(_mk(ts, "agent", ev, "Agent read site #{n}: {st}, {r} requests, hosts opened: {h}" + extra,
                           n=d.get("site_id", "?"), st=d.get("status", "?"), r=d.get("requests", 0), h=hosts))
        elif ev == "user_kind_set":
            out.append(_mk(ts, "you", ev, "You said who you are: {k}", k=user_kind.label(str(d.get("kind", "")))))
        elif ev == "setting_change":
            from secretary import settings_edit  # here: settings_edit imports undo, which this module imports

            label = settings_edit.label_of(str(d.get("key", "")))
            if "old" in d and "new" in d:
                out.append(_mk(ts, "you", ev, "You changed {k} from {a} to {b}", k=label, a=d["old"], b=d["new"]))
            else:
                out.append(_mk(ts, "you", ev, "You changed {k}", k=label))
        elif ev == "scout_done":
            out.append(_mk(ts, "agent", ev, "Agent checked the link for opportunity #{n}", n=d.get("opp_id", "?")))
        elif ev == "action_decision":
            act = repo.get_action(conn, int(d["action_id"])) if isinstance(d.get("action_id"), int) else None
            kind = act["kind"] if act else ""
            if kind in _SKIP_ACTION_KINDS:
                continue
            phrase = _ACTION_PHRASE.get(kind, "an action").replace("{item_id}", str((act or {}).get("payload", {}).get("item_id", "?")))
            verb = {"approved": "You approved", "rejected": "You declined", "snoozed": "You postponed"}.get(
                str(d.get("decision")), "You decided on")
            out.append(_mk(ts, "you", ev, verb + ": " + phrase))
            out[-1].why_not = undo.NOT_UNDOABLE_WHY.get(kind) or "the decision was acted on"
        elif ev == "done":
            out.append(_mk(ts, "you", ev, "You marked {x} as done", x=items.name(n)))
        elif ev == "not_relevant":
            out.append(_mk(ts, "you", ev, "You hid {x} as not relevant", x=items.name(n)))
        elif ev == "snooze":
            out.append(_mk(ts, "you", ev, "You snoozed {x} for {h} hours", x=items.name(n), h=d.get("hours", "?")))
        elif ev == "pause":
            out.append(_mk(ts, "you", ev, "You paused the agent"))
        elif ev == "resume":
            out.append(_mk(ts, "you", ev, "You resumed the agent"))
        elif ev == "opp_interested":
            out.append(_mk(ts, "you", ev, "You marked opportunity #{n} as interesting", n=d.get("opp_id", "?")))
        elif ev == "fix_date":
            out.append(_mk(ts, "you", ev, "You corrected the date of {x}", x=items.name(n)))
        elif ev == "item_text_fix":
            out.append(_mk(ts, "you", ev, "You corrected the {f} of {x}", f=" and ".join(d.get("fields") or ["text"]),
                           x=items.name(n)))
        elif ev == "mark_optional":
            out.append(_mk(ts, "you", ev, "You marked {x} as optional", x=items.name(n)))
        elif ev == "routine":
            out.append(_mk(ts, "you", ev, "You changed your daily routine"))
        elif ev == "interests":
            out.append(_mk(ts, "you", ev, "You changed your keep and skip lists"))
        elif ev == "requeue_filtered":
            out.append(_mk(ts, "agent", ev, f"Agent will read {_plural(int(d.get('count') or 0), 'skipped message')} again "
                                            "because your lists changed"))
        elif ev == "profile":
            out.append(_mk(ts, "you", ev, "You updated your profile ({f})", f=d.get("field", "a field")))
        elif ev == "personal_detail":
            out.append(_mk(ts, "you", ev, "You saved a personal detail ({k})", k=d.get("key", "?")))
        elif ev == "personal_detail_delete":
            out.append(_mk(ts, "you", ev, "You deleted a personal detail ({k})", k=d.get("key", "?")))
        elif ev == "contact_saved":
            out.append(_mk(ts, "you", ev, "You saved a contact"))
        elif ev == "conflict_resolved":
            out.append(_mk(ts, "you", ev, "You chose the date of {k} over {x}", k=items.name(d.get("kept_item_id")),
                           x=items.name(n)))
        elif ev == "correction":
            ck, rid = str(d.get("kind")), d.get("raw_item_id")
            x = items.name(d.get("item_id")) if d.get("item_id") else items.mail_title(rid)
            if ck == "wrong_skip":
                out.append(_mk(ts, "you", ev, "You said I should have kept an email: {x}", x=x))
            elif ck == "correct_skip":
                out.append(_mk(ts, "you", ev, "You said I was right to skip an email: {x}", x=x))
            elif ck == "should_skip":
                out.append(_mk(ts, "you", ev, "You said {x} should have been skipped, and I hid it", x=x))
            elif ck == "retype":
                before, after = (_ITEM_TYPE_WORD.get(str(d.get(k)), str(d.get(k))) for k in ("before", "after"))
                out.append(_mk(ts, "you", ev, f"You changed {{x}} from {before} to {after}", x=x))
            elif ck == "not_phishing":
                out.append(_mk(ts, "you", ev, "You said a warned email is not phishing: {x}", x=x))
        elif ev == "lesson_saved":
            what = {"keep_sender": "always keep mail from a sender", "skip_sender": "skip mail from a sender",
                    "triage_example": "an example of mail to keep or skip", "type_example": "an example of an item type"}
            out.append(_mk(ts, "you", ev, "You told me to remember a lesson: " + what.get(str(d.get("kind")), "a lesson")))
        elif ev == "lesson_removed":
            out.append(_mk(ts, "you", ev, "You told me to forget lesson #{n}", n=d.get("lesson_id", "?")))
        elif ev == "skill_saved":
            out.append(_mk(ts, "you", ev, "You saved skill {name}", name=d.get("name", "?")))
        elif ev == "skill_updated":
            out.append(_mk(ts, "you", ev, "You updated skill {name}", name=d.get("name", "?")))
        elif ev == "skill_toggled":
            state_word = "on" if d.get("enabled") else "off"
            out.append(_mk(ts, "you", ev, f"You turned skill {{name}} {state_word}", name=d.get("name", "?")))
        elif ev == "skill_removed":
            out.append(_mk(ts, "you", ev, "You removed skill {name}", name=d.get("name", "?")))
        elif ev == "skill_used":
            out.append(_mk(ts, "agent", ev, "Agent used skill {name}", name=d.get("name", "?")))
        elif ev == "promo_unsubscribe":
            sender = str(d.get("sender") or "a sender")
            host = str(d.get("host") or "")
            res = str(d.get("result") or "failed")
            if res == "confirmed":
                out.append(_mk(ts, "agent", ev, "Agent unsubscribed from {sender}" + (" ({host})" if host else ""),
                               sender=sender, host=host))
            elif res == "pressed":
                out.append(_mk(ts, "agent", ev,
                               "Agent pressed unsubscribe for {sender}" + (" ({host})" if host else "")
                               + ", but the page did not confirm",
                               sender=sender, host=host))
            elif res == "needs_you":
                out.append(_mk(ts, "agent", ev,
                               "Agent hid {sender}, but leaving the list needs you" + (" ({host})" if host else ""),
                               sender=sender, host=host))
            elif res == "unsafe":
                out.append(_mk(ts, "agent", ev,
                               "Agent hid {sender} and refused its unsafe unsubscribe link" + (" ({host})" if host else ""),
                               sender=sender, host=host))
            else:
                out.append(_mk(ts, "agent", ev,
                               "Agent hid {sender}, but could not finish leaving the list" + (" ({host})" if host else ""),
                               sender=sender, host=host))
            out[-1].why_not = "leaving a list cannot be undone here; the local hide rule can"
        elif ev == "memory_forget":
            what = {"keep_term": "an interest you wanted kept", "skip_term": "an interest you wanted skipped",
                    "profile": "a profile field"}.get(str(d.get("kind")), "a memory row")
            out.append(_mk(ts, "you", ev, "You told me to forget " + what))
        elif ev in ("triage_correct_skip", "triage_wrong_skip"):
            if d.get("correction_id"):
                continue  # the "correction" line above already says it
            out.append(_mk(ts, "you", ev, "You said a skipped message was " + ("rightly" if "correct" in ev else "wrongly")
                           + " skipped"))
        elif ev.startswith("study_block_"):
            out.append(_mk(ts, "you", ev, "You marked study block #{b} " + ev[len("study_block_"):], b=d.get("block_id", "?")))
        elif ev == "my_data_export":
            out.append(_mk(ts, "you", ev, "You exported your data to a file"))
        elif ev == "my_data_delete":
            counts = d.get("counts") if isinstance(d.get("counts"), dict) else {}
            what = _SCOPE_PHRASE.get(str(d.get("scope")), "some data")
            total = sum(v for v in counts.values() if isinstance(v, int))
            out.append(_mk(ts, "you", ev, f"You deleted {what} ({_plural(total, 'row')})"))
        elif ev == "my_data_wipe":
            out.append(_mk(ts, "you", ev, "You deleted all your data"))
        elif ev == "effort":
            out.append(_mk(ts, "you", ev, "You set the study time of {x}", x=items.name(n)))
        elif ev == "undo":
            out.append(_mk(ts, "you", ev, "You undid " + undo.describe(str(d.get("kind", "")))))
    tag()
    return out


_VIA_PHRASE = {"chat": "chat", "discord_dm": "Discord message", "dashboard": "dashboard", "button": "button"}


def _because(conn: sqlite3.Connection, events: list[Event]) -> None:
    """Owner lines end with the request that caused them: '— you said “...” (chat)' or '(Discord /done)'."""
    cache: dict[int, dict[str, Any] | None] = {}
    for e in events:
        if e.who != "you" or e.request_id is None:
            continue
        if e.request_id not in cache:
            cache[e.request_id] = requestlog.get(conn, e.request_id)
        req = cache[e.request_id]
        if req is None:
            continue
        words = req["text"]
        if req["via"] == "discord_command":
            raw = safe = f" (Discord {words or 'command'})"
        elif req["via"] in ("chat", "discord_dm") and words:
            raw = f" — you said “{words}” ({_VIA_PHRASE[req['via']]})"
            safe = f" — you said “{messages.esc(words)}” ({_VIA_PHRASE[req['via']]})"
        else:
            raw = safe = f" ({_VIA_PHRASE.get(req['via'], req['via'])})"
        e.text += raw
        e.safe += safe


_AGENT_WHY = "the agent did this by itself"


def _undo_marks(conn: sqlite3.Connection, events: list[Event], now: datetime) -> None:
    live = {aid: uid for aid, uid in undo.by_audit(conn, now=now).items()
            if undo.status(conn, uid, now=now) == "ok"}
    for e in events:
        if e.audit_id is not None and e.audit_id in live and e.who == "you":
            e.undo_id = live[e.audit_id]
        elif e.why_not is not None:
            continue  # already says why (an approved action names its own kind)
        elif e.kind in undo.NOT_UNDOABLE_WHY:
            e.why_not = undo.NOT_UNDOABLE_WHY[e.kind]
        elif e.who == "agent" and e.kind in ("found", "moved", "blocked", "skipped"):
            e.why_not = _AGENT_WHY


def timeline_events(conn: sqlite3.Connection, tz: Any, *, now: datetime, days: int) -> list[Event]:
    since = now.astimezone(timezone.utc) - timedelta(days=days)
    since_iso = repo.utc_iso(since)
    items = _Items(conn)
    events = _audit_events(conn, since, items)
    _because(conn, events)
    ingest_days = {e.ts.astimezone(tz).date() for e in events if e.kind == "ingest"}

    # what the agent found (and held back)
    for r in conn.execute(
            """SELECT i.id, i.type, i.title, i.course, i.suspicious, i.created_at, s.kind AS kind, s.name AS source_name,
                      EXISTS(SELECT 1 FROM mail_warning w WHERE w.raw_item_id = i.raw_item_id AND w.severity = 'high'
                             AND w.code != 'hidden_instructions') AS phish
               FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
               WHERE i.created_at >= ? AND i.type != 'noise' ORDER BY i.id""", (since_iso,)):
        ts = _utc(r["created_at"])
        info = items.get(int(r["id"])) or {"group": "other", "label": "a source", "sender": ""}
        if r["suspicious"] and r["phish"]:
            continue  # the "held back as possible phishing" line from the warning itself says why
        if r["suspicious"]:
            what = "an email" if info["group"] == "email" else "a page"
            events.append(_mk(ts, "agent", "blocked", f"Agent blocked: {what} tried to give it instructions "
                                                        f"(item #{r['id']} is held as data)"))
            continue
        frm, parts = _from_phrase(info)
        word = _ITEM_TYPE_WORD.get(r["type"], "an item")
        events.append(_mk(ts, "agent", "found", "Agent found " + word + ": {x}, " + frm, x=items.name(int(r["id"])), **parts))

    # deadlines the agent moved
    for r in conn.execute("SELECT * FROM item_revision WHERE created_at >= ? ORDER BY id", (since_iso,)):
        info = items.get(int(r["item_id"])) or {"group": "other", "label": "a source"}
        tail = ("{label} update" if info["group"] == "lms" else "email update" if info["group"] == "email" else "update")
        events.append(_mk(_utc(r["created_at"]), "agent", "moved",
                          "Agent moved {x} from " + _short_day(r["prev_due_date"]) + " to " + _short_day(r["new_due_date"])
                          + " (" + tail + ")", x=items.name(int(r["item_id"])), label=info["label"]))

    # skipped mail on days with no ingest line (older data, or collection that left no audit row)
    by_day: dict[date, list[str]] = {}
    for r in conn.execute("SELECT fetched_at FROM raw_item WHERE filtered_reason IS NOT NULL AND fetched_at >= ?",
                          (since_iso,)):
        by_day.setdefault(_utc(r["fetched_at"]).astimezone(tz).date(), []).append(r["fetched_at"])
    for day, stamps in by_day.items():
        if day not in ingest_days:
            events.append(_mk(_utc(max(stamps)), "agent", "skipped",
                              f"Agent skipped {_plural(len(stamps), 'message')} as promotions or not relevant"))

    # model use: a count per hour, never a prompt
    per_hour: dict[datetime, list[int]] = {}
    for r in conn.execute("SELECT started, error FROM run_log WHERE started >= ?", (since_iso,)):
        hour = _utc(r["started"]).astimezone(tz).replace(minute=0, second=0, microsecond=0)
        calls = per_hour.setdefault(hour, [0, 0])
        calls[0] += 1
        calls[1] += int(bool(r["error"]))
    for hour, (calls, failed) in per_hour.items():
        text = f"Agent asked the local model {_plural(calls, 'time')}" + (f" ({failed} failed)" if failed else "")
        events.append(_mk(hour.astimezone(timezone.utc), "agent", "model_calls", text))

    _undo_marks(conn, events, now)
    events.sort(key=lambda e: e.ts, reverse=True)
    return events[:MAX_EVENTS]


def build_timeline(conn: sqlite3.Connection, settings: Any, *, now: datetime, days: int = 7) -> dict[str, Any]:
    """The API shape: newest day first, newest line first inside a day. Nothing here holds a path or a prompt."""
    tz = settings.tz
    days = max(1, min(int(days), 90))
    events = timeline_events(conn, tz, now=now, days=days)
    grouped: dict[date, list[Event]] = {}
    for e in events:
        grouped.setdefault(e.ts.astimezone(tz).date(), []).append(e)
    today = now.astimezone(tz).date()
    out_days = []
    for d in sorted(grouped, reverse=True):
        label = "Today" if d == today else "Yesterday" if d == today - timedelta(days=1) else f"{d:%a} {d.day} {d:%b}"
        out_days.append({"date": d.isoformat(), "label": label, "events": [e.as_api(tz) for e in grouped[d]]})
    return {"days_back": days, "total": len(events), "days": out_days}


_SAFE_RE = re.compile(r"\n+")


def timeline_text(conn: sqlite3.Connection, settings: Any, *, now: datetime, days: int = 7, limit: int = 40) -> str:
    """The same lines as plain chat text, with untrusted parts escaped for Discord (`safe`)."""
    tz = settings.tz
    days = max(1, min(int(days), 90))
    events = timeline_events(conn, tz, now=now, days=days)[:limit]
    if not events:
        return f"Nothing to show for the last {_plural(days, 'day')}."
    lines = [f"What I did in the last {_plural(days, 'day')} (newest first):"]
    today, current = now.astimezone(tz).date(), None
    for e in events:
        d = e.ts.astimezone(tz).date()
        if d != current:
            current = d
            lines.append("**" + ("Today" if d == today else "Yesterday" if d == today - timedelta(days=1)
                                 else f"{d:%a} {d.day} {d:%b}") + "**")
        lines.append(f"{e.ts.astimezone(tz):%H:%M} {_SAFE_RE.sub(' ', e.safe)}")
    return "\n".join(lines)
