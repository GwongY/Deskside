"""Who the owner is (docs/FIRST_START_SPEC.md, "Who are you?"). Code only, no model.

One setting, `user_kind`: student | working | family | retired | other. No value counts as student, so someone who
used the app before the question existed sees no change. Everyone else has the school parts hidden or reworded;
nothing is deleted, and a school feature asked for by chat still works.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from secretary import requestlog, undo
from secretary.store import repo

KEY = "user_kind"
STUDY_TOOLS_KEY = "show_study_tools"
KINDS = ("student", "working", "family", "retired", "other")
_AS = {"student": "a student", "working": "working", "family": "a parent or family member", "retired": "retired",
       "other": "not a student"}
_AS_ZH = {"student": "學生", "working": "返工人士", "family": "家長／屋企人", "retired": "退休人士", "other": "唔係學生"}


def stored(conn: sqlite3.Connection) -> str | None:
    value = repo.get_setting(conn, KEY)
    return value if value in KINDS else None


def study_tools_override(conn: sqlite3.Connection) -> bool | None:
    value = repo.get_setting(conn, STUDY_TOOLS_KEY)
    if value in ("1", "true", "on"):
        return True
    if value in ("0", "false", "off"):
        return False
    return None


def show_study_tools(conn: sqlite3.Connection) -> bool:
    ov = study_tools_override(conn)
    if ov is not None:
        return ov
    return stored(conn) in (None, "student")


def is_student(conn: sqlite3.Connection) -> bool:
    return show_study_tools(conn)


def set_study_tools(conn: sqlite3.Connection, enabled: bool, *, now: datetime, lang: str = "en") -> str:
    """Explicitly turn study tools (courses, timetable, grades) on or off regardless of role."""
    repo.set_setting(conn, STUDY_TOOLS_KEY, "1" if enabled else "0")
    detail: dict[str, object] = {"show_study_tools": bool(enabled)}
    if requestlog.current() is not None:
        detail["request_id"] = requestlog.current()
    repo.audit(conn, "owner", "study_tools_set", detail, now=now)
    if lang == "zh-HK":
        return "已開啟學習工具（課程、時間表、成績）。" if enabled else "已隱藏學習工具。"
    return "Study tools are now shown." if enabled else "Study tools are now hidden."


def set_kind(conn: sqlite3.Connection, kind: str, *, now: datetime, lang: str = "en") -> str:
    """Save the owner's own choice at once, with undo. "not_student" keeps a non-student answer already given."""
    if kind == "not_student":
        kind = stored(conn) if stored(conn) not in (None, "student") else "other"
    if kind not in KINDS:
        raise ValueError("unknown kind")
    zh = lang == "zh-HK"
    if stored(conn) == kind and study_tools_override(conn) is None:
        return f"我已經當你係{_AS_ZH[kind]}。" if zh else f"I already have you down as {_AS[kind]}."
    tr = undo.begin(conn, "user_kind", {})
    repo.set_setting(conn, KEY, kind)
    conn.execute("DELETE FROM setting WHERE key = ?", (STUDY_TOOLS_KEY,))
    detail: dict[str, object] = {"kind": kind}
    if requestlog.current() is not None:
        detail["request_id"] = requestlog.current()
    repo.audit(conn, "owner", "user_kind_set", detail, now=now)
    undo.finish(tr, conn, now=now)
    if zh:
        change = "學校嘅嘢返晒嚟" if kind == "student" else "學校嘅嘢收埋咗"
        return f"好，已經當你係{_AS_ZH[kind]}，{change}（講「undo that」可以改返）。"
    change = "the school parts are back" if kind == "student" else "the school parts are hidden"
    return f"Done, I have you down as {_AS[kind]}, so {change} (say \"undo that\" to change back)."


def label(kind: str) -> str:
    return _AS.get(kind, kind)


_PROMPT_LINE = {
    "student": "The owner is a university student.",
    "working": "The owner is a working adult.",
    "family": "The owner is a parent.",
    "retired": "The owner is retired.",
    "other": "The owner is not a student.",
}


def prompt_line(kind: str | None) -> str:
    """One short line naming who the owner is, for triage and extraction prompts."""
    return _PROMPT_LINE.get(kind or "student", _PROMPT_LINE["student"])


# ---------------------------------------------------------------- "I'm not a student" in the owner's own words
# Conservative: the whole short message must be statements about who he is. "I'm a student at PolyU, when is the
# lab due?" is a question, so nothing here matches and it is answered as usual.

_I = r"(?:i\s*'?\s*a?m|im)\s+(?:now\s+)?"
_SCHOOL = (r"(?:polyu|hku|cuhk|hkust|cityu|hkbu|eduhk|lingnan|(?:the\s+)?university\s+of\s+(?:hong\s+kong|[a-z]+)"
           r"|[a-z]+\s+(?:university|college|school)|[a-z]{2,8})")
_EN = (
    ("not_student", _I + r"(?:not|no\s+longer)\s+(?:a\s+)?student(?:\s+(?:any\s*more|now))?"),
    ("student", _I + r"(?:still\s+)?(?:a|an)\s+(?:(?:university|college|secondary\s+school|full[\s-]time)\s+)?student"
                     r"(?:\s+(?:at|of|from)\s+" + _SCHOOL + r")?(?:\s+(?:now|again))?"),
    ("working", _I + r"(?:an\s+office\s+worker|a\s+working\s+(?:adult|person)|working\s+full[\s-]time|a\s+freelancer"
                     r"|freelancing|self[\s-]employed)(?:\s+now)?"),
    ("working", r"i\s+(?:now\s+)?(?:work\s+(?:full[\s-]time|in\s+an\s+office|for\s+myself)|have\s+a\s+full[\s-]time\s+job)"
                r"(?:\s+now)?"),
    ("family", _I + r"(?:a|an)\s+(?:(?:stay[\s-]at[\s-]home|full[\s-]time)\s+)?(?:parent|mum|mom|dad|mother|father|"
                    r"housewife|househusband|homemaker)"),
    ("retired", r"(?:" + _I + r"(?:already\s+)?retired|i(?:\s+have|\s*'ve)?\s+retired)(?:\s+now)?"),
)
_ZH_I = r"我(?:而家|依家|已經|已经)?"
_ZH_END = r"(?:嚟(?:㗎|架)?)?[啦喇呀啊喎㗎架了的]*"
_ZH = (
    ("not_student", _ZH_I + r"(?:唔(?:再)?係|不(?:再)?是)(?:個|个)?(?:學生|学生)"),
    ("student", _ZH_I + r"(?:仲)?(?:係|是)(?:一?(?:個|个|名))?(?:大學|大学|中學|中学)?(?:生|學生|学生)"),
    ("working", _ZH_I + r"(?:(?:係|是)(?:返工嘅|打工仔|上班族|自由工作者)|(?:喺|在)(?:office|寫字樓|写字楼|辦公室|办公室)(?:返工|工作|上班))"),
    ("family", _ZH_I + r"(?:係|是)(?:個|个)?(?:家長|家长|全職媽媽|全職爸爸|家庭主婦|家庭主妇|主婦)"),
    ("retired", _ZH_I + r"(?:退(?:咗|了)休|退休(?:咗|了)?|(?:係|是)退休人士)"),
)
_PATTERNS = tuple((k, re.compile(p + _ZH_END, re.I)) for k, p in _ZH) + tuple((k, re.compile(p, re.I)) for k, p in _EN)
_FILLER = re.compile(r"^(?:(?:actually|btw|by\s+the\s+way|fyi|just\s+so\s+you\s+know|please\s+note|hey|hi|ok(?:ay)?)"
                     r"(?:\s+that)?[,:\s]+)+", re.I)
_SPLIT = re.compile(r"[,.;!，。；！]|\band\b|\bbut\b", re.I)


def detect_statement(text: str) -> str | None:
    """"I'm not a student" / "我係學生" -> a kind (or "not_student"); anything else -> None."""
    t = (text or "").strip().replace("’", "'")
    if not t or len(t) > 120 or "\n" in t or t.endswith(("?", "？")):
        return None
    found: set[str] = set()
    for clause in _SPLIT.split(_FILLER.sub("", t)):
        clause = clause.strip()
        if not clause:
            continue
        kind = next((k for k, rx in _PATTERNS if rx.fullmatch(clause)), None)
        if kind is None:
            return None
        found.add(kind)
    if len(found) > 1:
        found.discard("not_student")
    return found.pop() if len(found) == 1 else None


# ---------------------------------------------------------------- fixed chat texts without school words

_SCHOOL_WORDS = re.compile(r"study|lecturer|lab report|hackathon|scholarship|internship|溫書|獎學金|實習|lecturer", re.I)
PLAIN_DEFAULT = "Ask what's coming up, ask me to remind you of something, or ask about your email or websites."


def plain_suggestions(items: list[str]) -> list[str]:
    return [s for s in items if not _SCHOOL_WORDS.search(s)]


def plain_reply(text: str) -> str:
    """The same fixed help text for someone who is not a student. Any other text is returned unchanged."""
    from secretary.chat import intents, routing, smalltalk

    swaps = {
        intents.GeneralHelpIntent.model_fields["clarification_prompt"].default: PLAIN_DEFAULT,
        routing._SETUP_HELP["en"]: ("Open Settings and press 'Open the setup guide'. It sets up the AI with one "
                                    "download, adds your websites, then does a first check. You can skip any step."),
        routing._SETUP_HELP["zh-HK"]: ("去 Settings 撳「Open the setup guide」。佢會一次過下載好 AI、加你嘅網站，"
                                       "然後做第一次檢查。每一步都可以跳過。"),
        routing._NO_AI_YET["en"]: ("The AI is not set up on this PC yet, so I only understand simple requests such as "
                                   "'What's on this week?'. Open Settings and press 'Open the setup guide' to add it."),
        smalltalk.GREETING_EN: ("Hi! I'm your secretary. Try \"What's on this week?\", "
                                "\"Remind me to call the bank on Friday\" or \"What can you do?\"."),
        smalltalk.GREETING_ZH: "你好！我係你嘅秘書。可以問我：「今個禮拜有咩事？」、「提醒我下星期五交租」。",
        smalltalk.THANKS_EN: "You're welcome! Ask me anything else about what's coming up.",
        smalltalk.THANKS_ZH: "唔使客氣！仲有咩事都可以問我。",
    }
    return swaps.get(text, text)
