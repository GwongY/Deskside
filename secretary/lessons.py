"""Lessons: what the owner taught the agent, saved only after a signed approval card
(docs/EXPLAIN_CORRECT_SPEC.md B2, B3). Code only; the model never writes, proposes or removes a lesson.

A correction (see `corrections.py`) changes ONE message. A lesson is the optional next step: "keep mail from
this sender from now on", "skip it", or "remember this as an example". It is proposed by code from the
correction, shown on a T2 card (local only, nothing leaves the device) and saved only when the owner taps
"Yes, remember". `save` recomputes the proposal and refuses any signed value that differs from it.

Kinds:
  keep_sender / skip_sender  put the sender on a list in the `interests` setting (applied in
                             `collect.mail_skip_decision`, after the fixed guards).
  triage_example / type_example  one example line for the triage or extraction prompt (a separate untrusted
                             block in the USER message, see `pipeline/lesson_prompt.py`). At most 40 active.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from secretary import prefs, undo
from secretary.pipeline.lesson_prompt import TRIAGE_KIND, TYPE_KIND, LessonExample
from secretary.safety import phishing
from secretary.safety.untrusted import detect_injection
from secretary.store import repo

MAX_EXAMPLES = 40
KEEP_SENDER = "keep_sender"
SKIP_SENDER = "skip_sender"
SENDER_KINDS = (KEEP_SENDER, SKIP_SENDER)
EXAMPLE_KINDS = (TRIAGE_KIND, TYPE_KIND)
ALL_KINDS = SENDER_KINDS + EXAMPLE_KINDS
_MAIL_SOURCE_KINDS = ("outlook",)  # same as collect.MAIL_KINDS; not imported to avoid a cycle
_SENDER_HISTORY = 20


@dataclass(frozen=True)
class Proposal:
    correction_id: int
    kind: str
    value: str
    sender: str
    subject: str
    label: str
    replaces: int | None = None  # the oldest active example, deactivated when the 40 are full

    def args(self) -> dict[str, str]:
        """The two values the approval token is signed over."""
        return {"kind": self.kind, "value": self.value}

    def question(self, lang: str = "en") -> str:
        zh = lang == "zh-HK"
        who = self.sender
        if self.kind == KEEP_SENDER:
            return (f"要唔要記住：以後 {who} 嘅郵件一律保留？" if zh else
                    f"Always keep mail from {who} from now on?")
        if self.kind == SKIP_SENDER:
            return (f"要唔要記住：以後 {who} 嘅郵件一律略過？" if zh else
                    f"Skip mail from {who} from now on?")
        if self.kind == TRIAGE_KIND:
            word_en, word_zh = ("kept", "保留") if self.label == "keep" else ("skipped", "略過")
            return (f"要唔要記住呢封做例子（以後似呢類嘅郵件要{word_zh}）？" if zh else
                    f"Remember this mail as an example of one that should be {word_en}?")
        return (f"要唔要記住呢封做例子（類型係「{self.label}」）？" if zh else
                f"Remember this mail as an example of type \"{self.label}\"?")

    def diff_summary(self, lang: str = "en") -> str:
        stays = "只存喺呢部電腦，唔會傳出去。" if lang == "zh-HK" else "Saved on this PC only. Nothing leaves this device."
        return f"{self.question(lang)} {stays}"


def example_value(sender: str, subject: str, label: str) -> str:
    return f"{sender} | {' '.join((subject or '').split())[:80]} | {label}"


def _course_code_seen(conn: sqlite3.Connection, sender: str) -> bool:
    from secretary.pipeline.triage import COURSE_CODE

    rows = conn.execute(
        """SELECT r.title, vault_body(r.id, r.body_text) AS body_text FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE s.kind = 'outlook' AND s.name LIKE ? ORDER BY r.id DESC LIMIT ?""",
        (f"%:{sender}", _SENDER_HISTORY)).fetchall()
    return any(COURSE_CODE.search(f"{r['title']}\n{r['body_text'] or ''}") for r in rows)


def _is_own(sender: str, own_addresses) -> bool:
    low = sender.casefold()
    return any(a and a.strip().casefold() in low for a in own_addresses)


def _active_examples_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM lesson WHERE active = 1 AND kind IN (?, ?)", EXAMPLE_KINDS).fetchone()[0])


def _oldest_example(conn: sqlite3.Connection) -> int | None:
    r = conn.execute("SELECT id FROM lesson WHERE active = 1 AND kind IN (?, ?) ORDER BY id LIMIT 1",
                     EXAMPLE_KINDS).fetchone()
    return int(r["id"]) if r else None


def propose(conn: sqlite3.Connection, correction_id: int, own_addresses=()) -> Proposal | None:
    """The lesson worth offering after this correction, or None. Never for an injection mail, a HIGH warning,
    a decoy, a non-mail source, the owner's own address or a correction that was undone."""
    c = conn.execute("SELECT * FROM correction WHERE id = ?", (int(correction_id),)).fetchone()
    if c is None or c["undone_at"] or c["lesson_id"] or c["kind"] == "not_phishing":
        return None
    raw_id = c["raw_item_id"]
    if raw_id is None and c["item_id"] is not None:
        r = conn.execute("SELECT raw_item_id FROM item WHERE id = ?", (c["item_id"],)).fetchone()
        raw_id = r["raw_item_id"] if r else None
    if raw_id is None:
        return None
    row = conn.execute(
        """SELECT r.id, r.title, vault_body(r.id, r.body_text) AS body_text, r.meta_json, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id WHERE r.id = ?""", (int(raw_id),)).fetchone()
    if row is None or row["kind"] not in _MAIL_SOURCE_KINDS:
        return None
    if detect_injection(f"{row['title']}\n{row['body_text'] or ''}"):
        return None
    try:
        warned = phishing.has_high(phishing.check_row(row["name"].split(":", 1)[-1], row["title"],
                                                      row["body_text"] or "", row["meta_json"]))
    except Exception:  # noqa: BLE001 - a broken re-check means: offer nothing
        return None
    if warned or repo.has_high_mail_warning(conn, int(raw_id)):
        return None
    sender = row["name"].split(":", 1)[-1].strip()
    if not sender or _is_own(sender, own_addresses):
        return None
    subject = " ".join((row["title"] or "").split())[:80]
    key = prefs.sender_key(sender)
    cur = prefs.load_interests(conn)
    kind, label = c["kind"], ""
    if kind == "wrong_skip":
        if key not in cur.keep_senders and prefs.can_add_sender(conn, sender, "keep"):
            p_kind, value = KEEP_SENDER, key
        else:
            p_kind, label = TRIAGE_KIND, "keep"
    elif kind == "should_skip":
        if _course_code_seen(conn, sender):
            return None  # mail with a course code is always shown; never teach "skip this sender"
        if key not in cur.skip_senders and prefs.can_add_sender(conn, sender, "skip"):
            p_kind, value = SKIP_SENDER, key
        else:
            p_kind, label = TRIAGE_KIND, "skip"
    elif kind == "correct_skip":
        p_kind, label = TRIAGE_KIND, "skip"
    elif kind == "retype":
        after = (c["after"] or "").strip()
        if not after:
            return None
        p_kind, label = TYPE_KIND, after
    else:
        return None
    if p_kind in SENDER_KINDS:
        return Proposal(int(correction_id), p_kind, value, sender, subject, "")
    value = example_value(sender, subject, label)
    dup = conn.execute("SELECT 1 FROM lesson WHERE active = 1 AND kind = ? AND sender = ? AND subject = ? AND label = ?",
                       (p_kind, key, subject, label)).fetchone()
    if dup:
        return None
    replaces = _oldest_example(conn) if _active_examples_count(conn) >= MAX_EXAMPLES else None
    return Proposal(int(correction_id), p_kind, value, sender, subject, label, replaces)


def save(conn: sqlite3.Connection, correction_id: int, kind: str, value: str, *, now: datetime,
         own_addresses=()) -> tuple[bool, int | None, str]:
    """Save the lesson the owner approved. The proposal is recomputed from the database and must equal what the
    card was signed over; anything else is refused. Returns (ok, lesson_id, message)."""
    p = propose(conn, correction_id, own_addresses)
    if p is None or p.kind != kind or p.value != value:
        return False, None, "That lesson no longer matches what I proposed, so I did not save it."
    key = prefs.sender_key(p.sender)
    before_interests = repo.get_setting(conn, "interests")
    replaced: dict[str, int] = {}
    if p.replaces is not None:
        replaced[str(p.replaces)] = 1
        conn.execute("UPDATE lesson SET active = 0, removed_at = ? WHERE id = ?", (repo.utc_iso(now), p.replaces))
    cur = conn.execute(
        "INSERT INTO lesson(created_at, kind, sender, subject, label, correction_id, active) VALUES (?, ?, ?, ?, ?, ?, 1)",
        (repo.utc_iso(now), p.kind, key, p.subject if p.kind in EXAMPLE_KINDS else None, p.label or None,
         p.correction_id))
    lid = int(cur.lastrowid)
    conn.execute("UPDATE correction SET lesson_id = ? WHERE id = ?", (lid, p.correction_id))
    if p.kind == KEEP_SENDER:
        prefs.set_sender_rule(conn, p.sender, "keep")
    elif p.kind == SKIP_SENDER:
        prefs.set_sender_rule(conn, p.sender, "skip")
    conn.commit()
    repo.audit(conn, "owner", "lesson_saved", {"lesson_id": lid, "correction_id": p.correction_id, "kind": p.kind},
               now=now)
    ref = {"lesson_id": lid, "replaced_ids": [int(i) for i in replaced]}
    after = undo.read_state(conn, "lesson_add", ref)
    before = {"lesson_id": lid, "active": None, "replaced": replaced, "interests": before_interests}
    last = conn.execute("SELECT MAX(id) AS m FROM audit").fetchone()
    if after is not None:
        undo.record(conn, "lesson_add", before, after, audit_id=last["m"] if last else None, now=now)
    repo.append_audit_chain(conn, run_id=f"lesson-{lid}", node_name="lesson_saved", tier="T2", status="ok", now=now)
    return True, lid, "Remembered. I will use it from the next mail on. You can see and remove it under "\
                      "\"what have you learned\"."


def remove(conn: sqlite3.Connection, lesson_id: int, *, now: datetime) -> bool:
    """Forget one lesson (undoable). A sender lesson also takes the sender off the keep or skip list."""
    row = conn.execute("SELECT * FROM lesson WHERE id = ? AND active = 1", (int(lesson_id),)).fetchone()
    if row is None:
        return False
    tr = undo.begin(conn, "lesson_remove", {"lesson_id": int(lesson_id), "replaced_ids": []})
    conn.execute("UPDATE lesson SET active = 0, removed_at = ? WHERE id = ?", (repo.utc_iso(now), int(lesson_id)))
    if row["kind"] in SENDER_KINDS:
        cur = prefs.load_interests(conn)
        lst = cur.keep_senders if row["kind"] == KEEP_SENDER else cur.skip_senders
        if row["sender"] in lst:
            prefs.set_sender_rule(conn, row["sender"], None)
    conn.commit()
    repo.audit(conn, "owner", "lesson_removed", {"lesson_id": int(lesson_id), "kind": row["kind"]}, now=now)
    undo.finish(tr, conn, now=now)
    repo.append_audit_chain(conn, run_id=f"lesson-{lesson_id}", node_name="lesson_removed", tier="T1", status="ok",
                            now=now)
    return True


def list_lessons(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, created_at, kind, sender, subject, label FROM lesson WHERE active = 1 ORDER BY id DESC")]


def describe(row: dict, lang: str = "en") -> str:
    zh = lang == "zh-HK"
    who, subj, label = row.get("sender") or "", row.get("subject") or "", row.get("label") or ""
    if row["kind"] == KEEP_SENDER:
        return f"一律保留 {who} 嘅郵件" if zh else f"Always keep mail from {who}"
    if row["kind"] == SKIP_SENDER:
        return f"一律略過 {who} 嘅郵件" if zh else f"Skip mail from {who}"
    if row["kind"] == TRIAGE_KIND:
        return (f"例子：{who}「{subj}」要{'保留' if label == 'keep' else '略過'}" if zh else
                f"Example: \"{subj}\" from {who} should be {'kept' if label == 'keep' else 'skipped'}")
    return f"例子：{who}「{subj}」係{label}" if zh else f"Example: \"{subj}\" from {who} is a {label}"


def list_text(conn: sqlite3.Connection, lang: str = "en") -> str:
    rows = list_lessons(conn)
    if not rows:
        return ("我而家未記住任何教訓。你糾正我嘅時候，我會問你要唔要記住。" if lang == "zh-HK" else
                "I have not learned anything yet. When you correct me I will ask if you want me to remember it.")
    head = "我記住嘅教訓：" if lang == "zh-HK" else "What I have learned from you:"
    tail = "講「忘記教訓 N」就可以移除。" if lang == "zh-HK" else 'Say "forget lesson N" to remove one.'
    return "\n".join([head, *[f"#{r['id']} {describe(r, lang)}" for r in rows], tail])


def active_examples(conn: sqlite3.Connection) -> list[LessonExample]:
    """The approved examples for the prompts, newest first, at most 40."""
    try:
        rows = conn.execute(
            "SELECT kind, sender, subject, label FROM lesson WHERE active = 1 AND kind IN (?, ?) "
            "ORDER BY id DESC LIMIT ?", (*EXAMPLE_KINDS, MAX_EXAMPLES)).fetchall()
    except sqlite3.OperationalError:  # a database from before the lesson table
        return []
    return [LessonExample(r["kind"], r["sender"] or "", r["subject"] or "", r["label"] or "") for r in rows]
