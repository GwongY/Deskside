"""'What do you remember about me?' (docs/LOYAL_UPGRADES_SPEC.md B2). Code only: no model, no network.

One read-only view over stores that already exist (profile, interests, sender rules, lessons, contacts, study
preferences, setting overrides, sites, personal details), plus a preview of exactly what the triage and
extraction prompts are told about the owner. The preview is built by the same functions the live prompts use
(`triage._owner_block`, `lesson_prompt.render_block`), so the page can't drift from what the model sees.

Rules this module keeps:
- The model never writes these rows: they come only from the owner's own words or a card he approved. What is learned
  from chats, mail and the calendar is kept apart (secretary/memory_learn.py) and has its own part of the page.
- Personal details and the student number are shown masked. No file path is shown.
- `forget` removes exactly one row, and every forget can be undone from the timeline (the existing undo kinds
  `prefs_change`, `lesson_remove` and `profile_edit`).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from secretary import lessons, prefs, undo
from secretary.config import Settings
from secretary.pipeline import lesson_prompt
from secretary.pipeline.triage import _owner_block
from secretary.store import repo

MASKED_PROFILE = {"student_id", "email", "gpa"}
FORGET_KINDS = ("keep_term", "skip_term", "lesson", "profile")


def _mask_profile(key: str, value: str) -> str:
    v = value or ""
    if key not in MASKED_PROFILE:
        return v
    if key == "email" and "@" in v:
        user, _, host = v.partition("@")
        return f"{user[:1]}***@{host}"
    return f"****{v[-2:]}" if len(v) > 4 else "****"


def _overrides(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    from secretary.settings_edit import OVERRIDE_PREFIX, is_secret_name
    out = []
    for r in conn.execute("SELECT key, value FROM setting WHERE key LIKE ? ORDER BY key", (OVERRIDE_PREFIX + "%",)):
        name = r["key"][len(OVERRIDE_PREFIX):]
        try:
            val = json.loads(r["value"])
        except ValueError:
            val = r["value"]
        out.append({"name": name, "value": "set" if is_secret_name(name) else val})
    return out


def _study_prefs(conn: sqlite3.Connection) -> dict[str, Any] | None:
    if repo.get_setting(conn, "study_prefs") is None:
        return None
    p = prefs.load_study_prefs(conn)
    return {"window": f"{p.window_start:%H:%M}-{p.window_end:%H:%M}", "days": prefs.format_days(p.study_days),
            "max_hours_per_day": p.max_hours_per_day, "block_minutes": p.block_minutes, "prefer": p.prefer}


def model_preview(conn: sqlite3.Connection) -> dict[str, str]:
    """The exact owner block (triage system prompt) and lesson blocks (triage and extraction user messages).

    The lesson blocks are rendered for no particular sender, so they show the newest examples; for a real mail
    the same sender's examples come first. The untrusted tag is random on every call, as in the live prompts."""
    interests = prefs.load_interests(conn)
    profile = repo.get_profile(conn)
    examples = lessons.active_examples(conn)
    return {
        "owner_block": _owner_block(interests, profile).strip(),
        "triage_lessons": lesson_prompt.render_block(examples, (lesson_prompt.TRIAGE_KIND,), ""),
        "extract_lessons": lesson_prompt.render_block(examples, (lesson_prompt.TYPE_KIND,), ""),
        "note": ("This is everything about you that goes into the mail prompts. Your name, student number, "
                 "contacts and personal details are never sent to the model."),
    }


def sections(conn: sqlite3.Connection, settings: Settings, vault: Any | None = None) -> dict[str, Any]:
    """Every section of the Memory page. Mail-derived text (sender names, lesson subjects) is untrusted: the page
    shows it with textContent."""
    interests = prefs.load_interests(conn)
    profile = repo.get_profile(conn)
    details: list[dict[str, Any]] = []
    if vault is not None:
        from secretary.mydata import _mask_view
        try:
            details = _mask_view(vault)
        except Exception:  # noqa: BLE001 - a locked or missing vault shows no rows
            details = []
    sites = [{"name": s.name, "kind": s.kind, "enabled": bool(s.enabled)} for s in repo.list_sites(conn)]
    return {
        "profile": [{"key": k, "value": _mask_profile(k, v), "masked": k in MASKED_PROFILE}
                    for k, v in sorted(profile.items())],
        "interests": {"keep": list(interests.keep), "skip": list(interests.skip)},
        "senders": {"keep": list(interests.keep_senders), "skip": list(interests.skip_senders)},
        "lessons": [{"id": r["id"], "kind": r["kind"], "text": lessons.describe(r), "created_at": r["created_at"]}
                    for r in lessons.list_lessons(conn)],
        "contacts": [{"address": c["address"], "name": c["name"]} for c in repo.list_contacts(conn)],
        "study_prefs": _study_prefs(conn),
        "overrides": _overrides(conn),
        "sites": sites,
        "personal_details": details,
        "model_preview": model_preview(conn),
        "rule": "Under “Things I learned” are lines I picked up from your chats, mail and calendar; turn that off there. Every other row came from your own words or a card you approved.",
    }


def counts(data: dict[str, Any]) -> dict[str, int]:
    return {
        "profile fields": len(data["profile"]),
        "interests": len(data["interests"]["keep"]) + len(data["interests"]["skip"]),
        "sender rules": len(data["senders"]["keep"]) + len(data["senders"]["skip"]),
        "lessons": len(data["lessons"]),
        "saved contacts": len(data["contacts"]),
        "study preferences": 1 if data["study_prefs"] else 0,
        "changed settings": len(data["overrides"]),
        "sites": len(data["sites"]),
        "personal details": len(data["personal_details"]),
    }


_ZH = {"profile fields": "個人資料欄", "interests": "興趣字眼", "sender rules": "寄件人規則", "lessons": "教訓",
       "saved contacts": "聯絡人", "study preferences": "溫習設定", "changed settings": "改過嘅設定",
       "sites": "網站", "personal details": "個人資料（已遮蓋）"}


def summary_text(conn: sqlite3.Connection, settings: Settings, lang: str = "en") -> str:
    """The chat answer to 'what do you remember about me': counts per section, then where to see and delete."""
    data = sections(conn, settings)
    c = {k: v for k, v in counts(data).items() if v}
    zh = lang == "zh-HK"
    if not c:
        return ("我未記住任何關於你嘅嘢。" if zh else "I don't remember anything about you yet.")
    if zh:
        lines = ["我記住關於你嘅嘢："] + [f"- {_ZH[k]}：{v}" for k, v in c.items()]
        lines.append("喺桌面版「Memory」頁可以逐行睇同刪除，亦睇到我交俾模型嘅內容。")
    else:
        lines = ["What I remember about you:"] + [f"- {k}: {v}" for k, v in c.items()]
        lines.append("The Memory page in the desktop app shows each row, lets you delete it, and shows exactly "
                     "what the model is told about you.")
    return "\n".join(lines)


def forget(conn: sqlite3.Connection, kind: str, key: str, *, now: datetime) -> dict[str, Any]:
    """Remove exactly one memory row. Undoable from the timeline. Returns {ok, message}."""
    if kind not in FORGET_KINDS:
        return {"ok": False, "message": "I can't forget that kind of row here."}
    key = (key or "").strip()
    if kind in ("keep_term", "skip_term"):
        cur = prefs.load_interests(conn)
        pool = cur.keep if kind == "keep_term" else cur.skip
        term = key.casefold()
        if term not in pool:
            return {"ok": False, "message": "That interest is not in your list."}
        tr = undo.begin(conn, "prefs_change", {})
        prefs.update_interests(conn, remove=term)
        repo.audit(conn, "owner", "memory_forget", {"kind": kind}, now=now)
        undo.finish(tr, conn, now=now)
        return {"ok": True, "message": f'Forgot "{term}". You can undo this from the timeline.'}
    if kind == "lesson":
        try:
            lid = int(key)
        except ValueError:
            return {"ok": False, "message": "No such lesson."}
        if not lessons.remove(conn, lid, now=now):
            return {"ok": False, "message": "No such lesson."}
        return {"ok": True, "message": f"Forgot lesson #{lid}. You can undo this from the timeline."}
    profile = repo.get_profile(conn)
    if key not in profile:
        return {"ok": False, "message": "That profile field is not stored."}
    tr = undo.begin(conn, "profile_edit", {"field": key})
    conn.execute("DELETE FROM profile WHERE key = ?", (key,))
    conn.commit()
    repo.audit(conn, "owner", "memory_forget", {"kind": "profile", "field": key}, now=now)
    undo.finish(tr, conn, now=now)
    return {"ok": True, "message": f"Forgot your {key.replace('_', ' ')}. You can undo this from the timeline."}
