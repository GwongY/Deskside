"""Corrections: the owner says "you got that one wrong" (docs/EXPLAIN_CORRECT_SPEC.md B1). Code only.

A correction changes exactly ONE message or item, is written to the `correction` table, audited with the id of
the request that asked for it, and undoable. It never changes anything about the sender or other mail; that is
what a lesson is for, and a lesson is saved only after the owner approves a signed card (`lessons.py`).

The words come from `chat.intents.detect_correction` (the owner's own text, run by code). The new type of a
retype comes from those words too; with none, `apply` asks. Nothing here reads model output.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from secretary import explain, lessons, requestlog, undo
from secretary.safety import phishing
from secretary.store import repo

TYPE_LABEL = {"deadline": ("a deadline", "死線"), "event": ("an optional event", "選擇性活動"),
              "announcement": ("an announcement", "公告"), "noise": ("not important", "唔重要")}
_UNDO_EN = ' Say "undo" to put it back.'
_UNDO_ZH = "想還原就講「undo」。"


@dataclass
class Outcome:
    """What the chat shows. `message` is for the page (titles are untrusted: textContent), `discord_message` has
    titles defanged, `minimal_message` names no title. `offer` is a lesson worth asking about, or None."""
    message: str
    discord_message: str
    minimal_message: str
    ok: bool = False
    correction_id: int | None = None
    offer: lessons.Proposal | None = None


def own_addresses(settings: Any, conn: sqlite3.Connection) -> list[str]:
    """The owner's own mail addresses: no lesson is ever proposed about them."""
    found = [getattr(settings, "gmail_address", ""), getattr(settings, "outlook_send_account", "")]
    for key, value in repo.get_profile(conn).items():
        if "mail" in key.lower() and "@" in str(value):
            found.append(str(value))
    return [a.strip() for a in found if a and a.strip()]


def _same(text: str) -> Outcome:
    return Outcome(text, text, text)


def _titled(en: str, zh: str, lang: str, title: str) -> Outcome:
    """`en` / `zh` hold {t} for the untrusted title."""
    fmt = zh if lang == "zh-HK" else en
    q = f"“{title}”"
    return Outcome(fmt.format(t=q), fmt.format(t=f"“{phishing.defang_text(title)}”"),
                   fmt.format(t="嗰封訊息" if lang == "zh-HK" else "that message"))


def _ask_which(cands: list[explain.Candidate], kind: str, lang: str) -> Outcome:
    zh = lang == "zh-HK"
    head = "我搵到幾個，你指邊個？" if zh else "I found several. Which one do you mean?"
    tail = ("講多一次，加上 #編號，例如「" + _say(kind, True, cands[0][1]) + "」。" if zh else
            "Say it again with the #number, for example \"" + _say(kind, False, cands[0][1]) + "\".")

    def line(c: explain.Candidate, safe: bool) -> str:
        label = ("skipped mail" if c[0] == "skipped_mail" else "item") + f" #{c[1]}"
        return f"- {label}: “{phishing.defang_text(c[2]) if safe else c[2]}”"
    minimal = "有幾個符合，請打開桌面版揀。" if zh else "Several match. Open the desktop app to choose."
    return Outcome("\n".join([head, *(line(c, False) for c in cands), tail]),
                   "\n".join([head, *(line(c, True) for c in cands), tail]), minimal)


def _say(kind: str, zh: bool, ident: int) -> str:
    en = {"wrong_skip": f"you should have kept #{ident}", "correct_skip": f"right, skip #{ident}",
          "should_skip": f"this is spam #{ident}", "retype": f"it's optional #{ident}",
          "not_phishing": f"it's not phishing #{ident}"}
    cn = {"wrong_skip": f"唔應該 skip #{ident}", "correct_skip": f"啱，skip #{ident}",
          "should_skip": f"唔使理 #{ident}", "retype": f"佢係 optional #{ident}",
          "not_phishing": f"唔係 phishing #{ident}"}
    return (cn if zh else en)[kind]


def _resolve(conn: sqlite3.Connection, intent: Any, now: datetime) -> tuple[explain.Candidate | None, Outcome | None]:
    """The one message the owner means, or an Outcome asking / saying there is none."""
    lang = intent.reply_language
    aspect = "skipped" if intent.kind in ("wrong_skip", "correct_skip") else None
    if intent.item_id or intent.title_hint:
        cands = explain.find_candidates(conn, intent.title_hint, intent.item_id, aspect=aspect)
        if not cands:
            return None, _same(explain.not_found_text(lang))
        if len(cands) > 1:
            return None, _ask_which(cands, intent.kind, lang)
        return cands[0], None
    last = explain.last_explained(conn, now=now)
    if last is not None:
        kind, ident = last
        found = explain.find_candidates(conn, None, str(ident), aspect="skipped" if kind == "skipped_mail" else None)
        found = [c for c in found if c[0] == kind]
        if found:
            return found[0], None
    zh = lang == "zh-HK"
    return None, _same("你指邊封？講個標題或者 #編號，或者先問我「點解 skip 咗…」。" if zh else
                       "Which message do you mean? Say its title or #number, or ask me \"why did you skip ...\" first.")


def _sender_of(conn: sqlite3.Connection, raw_id: int) -> str:
    r = conn.execute("SELECT s.kind, s.name FROM raw_item r JOIN source s ON s.id = r.source_id WHERE r.id = ?",
                     (raw_id,)).fetchone()
    return " ".join(r["name"].split(":", 1)[-1].split()).casefold() if r and r["kind"] == "outlook" else ""


def _record(conn: sqlite3.Connection, kind: str, *, raw_id: int | None, item_id: int | None, before: str,
            after: str, now: datetime) -> int:
    sender = _sender_of(conn, raw_id) if raw_id is not None else ""
    cur = conn.execute(
        "INSERT INTO correction(ts, kind, raw_item_id, item_id, sender, before, after, request_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (repo.utc_iso(now), kind, raw_id, item_id, sender or None, before, after, requestlog.current()))
    conn.commit()
    return int(cur.lastrowid)


def _finish(conn: sqlite3.Connection, cid: int, kind: str, *, raw_id: int | None, item_id: int | None, before: str,
            after: str, now: datetime) -> None:
    """The correction's own audit row (ids and codes only) and its audit_chain entry."""
    repo.audit(conn, "owner", "correction", {"correction_id": cid, "kind": kind, "raw_item_id": raw_id,
                                             "item_id": item_id, "before": before, "after": after}, now=now)
    repo.append_audit_chain(conn, run_id=f"correction-{cid}", node_name=f"correction_{kind}", tier="T1",
                            status="ok", now=now)


def apply(conn: sqlite3.Connection, intent: Any, *, now: datetime, own: list[str] | None = None) -> Outcome:
    """Carry out one correction the owner asked for. Never raises for a missing or wrong target: it explains."""
    lang = intent.reply_language
    zh = lang == "zh-HK"
    cand, outcome = _resolve(conn, intent, now)
    if cand is None:
        return outcome or _same(explain.not_found_text(lang))
    target_kind, ident, title = cand
    kind = intent.kind
    if kind == "retype" and intent.value is None:
        return _same("你想佢係乜？死線、選擇性活動、公告定係唔重要？例如講「佢係 optional」。" if zh else
                     'What should it be: a deadline, an optional event, an announcement or not important? '
                     'For example say "it\'s optional".')
    if kind in ("wrong_skip", "correct_skip"):
        out = _skip_verdict(conn, kind, target_kind, ident, title, lang, now)
    elif kind == "should_skip":
        out = _should_skip(conn, target_kind, ident, title, lang, now)
    elif kind == "retype":
        out = _retype(conn, target_kind, ident, title, intent.value, lang, now)
    else:
        out = _not_phishing(conn, target_kind, ident, title, lang, now)
    if out.ok and out.correction_id is not None:
        out.offer = lessons.propose(conn, out.correction_id, own or [])
    return out


def _raw_of(conn: sqlite3.Connection, target_kind: str, ident: int) -> int | None:
    if target_kind == "skipped_mail":
        return ident
    r = conn.execute("SELECT raw_item_id FROM item WHERE id = ?", (ident,)).fetchone()
    return int(r["raw_item_id"]) if r else None


def _skip_verdict(conn: sqlite3.Connection, kind: str, target_kind: str, ident: int, title: str, lang: str,
                  now: datetime) -> Outcome:
    raw_id = _raw_of(conn, target_kind, ident)
    row = conn.execute("SELECT filtered_reason FROM raw_item WHERE id = ?", (raw_id,)).fetchone() if raw_id else None
    if row is None or row["filtered_reason"] is None:
        return _titled("I did not skip {t}, so there is nothing to correct there.",
                       "我冇 skip {t}，所以冇嘢要改。", lang, title)
    before = str(row["filtered_reason"])
    tr = undo.begin(conn, "correction_skip_label", {"raw_item_id": raw_id})
    cid = _record(conn, kind, raw_id=raw_id, item_id=None, before=before,
                  after="kept" if kind == "wrong_skip" else "skipped", now=now)
    repo.label_skip(conn, raw_id, "wrong_skip" if kind == "wrong_skip" else "correct_skip", now=now,
                    extra={"correction_id": cid})
    _finish(conn, cid, kind, raw_id=raw_id, item_id=None, before=before,
            after="kept" if kind == "wrong_skip" else "skipped", now=now)
    undo.finish(tr, conn, now=now)
    if kind == "wrong_skip":
        out = _titled("Sorry, I got {t} wrong. I will read it in full the next time I collect." + _UNDO_EN,
                      "唔好意思，我睇錯咗 {t}。下次收取嗰陣我會完整讀佢。" + _UNDO_ZH, lang, title)
    else:
        out = _titled("Good, {t} stays skipped. I noted I got that one right." + _UNDO_EN,
                      "好，{t} 繼續略過。我記低咗呢次係啱嘅。" + _UNDO_ZH, lang, title)
    out.ok, out.correction_id = True, cid
    return out


def _should_skip(conn: sqlite3.Connection, target_kind: str, ident: int, title: str, lang: str,
                 now: datetime) -> Outcome:
    if target_kind != "item":
        return _titled("{t} is already skipped.", "{t} 已經略過咗。", lang, title)
    row = conn.execute("SELECT raw_item_id, status FROM item WHERE id = ?", (ident,)).fetchone()
    if row is None or row["status"] != "active":
        return _titled("{t} is not on your list any more.", "{t} 已經唔喺你嘅清單。", lang, title)
    raw_id = int(row["raw_item_id"])
    tr = undo.begin(conn, "item_done", {"item_id": ident})
    cid = _record(conn, "should_skip", raw_id=raw_id, item_id=ident, before="shown", after="hidden", now=now)
    repo.dismiss_item(conn, ident)  # this one item only: no sender feedback, no sender rule
    _finish(conn, cid, "should_skip", raw_id=raw_id, item_id=ident, before="shown", after="hidden", now=now)
    undo.finish(tr, conn, now=now)
    out = _titled("Done: I hid {t}. I changed only that one." + _UNDO_EN,
                  "搞掂：我收埋咗 {t}。只改咗呢個。" + _UNDO_ZH, lang, title)
    out.ok, out.correction_id = True, cid
    return out


def _retype(conn: sqlite3.Connection, target_kind: str, ident: int, title: str, value: str, lang: str,
            now: datetime) -> Outcome:
    if target_kind != "item":
        return _titled("{t} was skipped, so it has no type to change.", "{t} 被略過咗，冇類型可以改。", lang, title)
    row = conn.execute("SELECT type, due_at, raw_item_id FROM item WHERE id = ?", (ident,)).fetchone()
    if row is None:
        return _same(explain.not_found_text(lang))
    old = str(row["type"])
    en_new, zh_new = TYPE_LABEL[value]
    if old == value:
        return _titled("{t} is already " + en_new + ".", "{t} 本來已經係" + zh_new + "。", lang, title)
    if value == "deadline" and not row["due_at"]:
        return _titled("I cannot make {t} a deadline: I found no date in it. Tell me the date first "
                       "(for example \"the due date is 20 Dec\").",
                       "我唔可以將 {t} 當死線：我搵唔到日期。你先話我知日期。", lang, title)
    raw_id = int(row["raw_item_id"])
    tr = undo.begin(conn, "item_retype", {"item_id": ident})
    cid = _record(conn, "retype", raw_id=raw_id, item_id=ident, before=old, after=value, now=now)
    conn.execute("UPDATE item SET type = ? WHERE id = ?", (value, ident))
    if old == "deadline":  # a block planned for it is no longer needed: offer a re-plan
        repo.mark_study_plan_stale(conn, now=now, item_id=ident, commit=False)
    conn.commit()
    _finish(conn, cid, "retype", raw_id=raw_id, item_id=ident, before=old, after=value, now=now)
    undo.finish(tr, conn, now=now)
    out = _titled("Done: {t} is now " + en_new + ". I changed only that one." + _UNDO_EN,
                  "搞掂：{t} 而家係" + zh_new + "。只改咗呢個。" + _UNDO_ZH, lang, title)
    out.ok, out.correction_id = True, cid
    return out


def _not_phishing(conn: sqlite3.Connection, target_kind: str, ident: int, title: str, lang: str,
                  now: datetime) -> Outcome:
    raw_id = _raw_of(conn, target_kind, ident)
    rows = repo.mail_warning_rows(conn, raw_id) if raw_id else []
    if not rows:
        return _titled("There is no open warning on {t}.", "{t} 冇未處理嘅警告。", lang, title)
    codes = ",".join(sorted({str(r["code"]) for r in rows}))
    tr = undo.begin(conn, "mail_warning_dismiss", {"raw_item_id": raw_id})
    cid = _record(conn, "not_phishing", raw_id=raw_id, item_id=None, before=codes, after="dismissed", now=now)
    dismissed, released = repo.dismiss_mail_warnings(conn, raw_id, now=now)
    _finish(conn, cid, "not_phishing", raw_id=raw_id, item_id=None, before=codes, after="dismissed", now=now)
    undo.finish(tr, conn, now=now)
    out = _titled("OK, I removed the warning on {t} and released what it held. Other mail from that sender is "
                  "still checked." + _UNDO_EN,
                  "好，我拎走咗 {t} 嘅警告，亦放返之前扣住嘅項目。同一寄件人嘅其他郵件照樣檢查。" + _UNDO_ZH, lang, title)
    out.ok, out.correction_id = True, cid
    return out
