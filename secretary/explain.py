"""'Why did you do that?' (docs/EXPLAIN_CORRECT_SPEC.md, Package A). Code only, no model.

Every answer is built from stored facts: the rule that decided (`filtered_reason`, `item.type`, the 48-hour
test, `opportunity.fit_reason`, `mail_warning`, `item.suspicious`, the owner's skip list) with the values
filled in by code into fixed English and Cantonese sentences.

Untrusted text: a mail subject or title, an evidence quote, a warning's evidence line, a sender name and the
local model's own triage reason (`raw_item.filtered_detail`, written after it read the mail) all came from mail
or from a model that read mail. They never become part of a sentence the agent could act on. Quotes are kept in
`Explanation.quoted`, each with a kind, and `explanation_text` labels them as quotes ("the local model said").
The page shows them with textContent; Discord replies pass `safe=True`, which defangs host names and links.

Nothing here writes to the database except `remember` (the `last_explained` setting that Package B reads).
The hidden decoy message (source.kind='decoy') is never found, never explained.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from secretary.pipeline import uncertainty
from secretary.prefs import interest_verdict, load_interests
from secretary.safety import phishing
from secretary.safety.untrusted import detect_injection
from secretary.store import repo

LAST_EXPLAINED_KEY = "last_explained"
LAST_EXPLAINED_MINUTES = 15
URGENT_HOURS = 48
MAX_CHOICES = 3

# On since Package B: a reply offers only corrections the chat really handles (`chat.intents.detect_correction`
# accepts every phrase in `_correction_hint`; tests/test_corrections_lessons.py checks it).
CORRECTION_HINTS = True

Aspect = str  # 'skipped' | 'type' | 'urgent' | 'opportunity' | 'warning' | 'suspicious'
ASPECTS = ("skipped", "type", "urgent", "opportunity", "warning", "suspicious")
_HK = ZoneInfo("Asia/Hong_Kong")


@dataclass(frozen=True)
class Explanation:
    target_kind: str          # 'skipped_mail' | 'item' | 'not_found'
    target_id: int | None     # raw_item.id for skipped mail, item.id for items
    title: str                # untrusted: the mail subject / item title, display via textContent/defang
    decision: str             # 'skipped' | 'type' | 'urgent' | 'opportunity_fit' | 'warning' | 'suspicious' | 'hidden_by_skip_word'
    rule: str                 # code naming the rule that decided
    sentences: list[str]      # fixed English sentences with values filled by code
    quoted: list[str]         # untrusted quotes, shown separately and labelled
    can_correct: list[str]    # correction kinds that apply (Package B)
    quote_kinds: list[str] = field(default_factory=list)   # one per quote: model_reason | evidence | warning_evidence
    facts: dict[str, Any] = field(default_factory=dict, compare=False)  # values the sentences are built from

    def as_dict(self, lang: str = "en", *, safe: bool = False) -> dict[str, Any]:
        return {"target_kind": self.target_kind, "target_id": self.target_id, "title": self.title,
                "decision": self.decision, "rule": self.rule,
                "sentences": render_sentences(self, lang, safe=safe),
                "quoted": [{"kind": k, "label": _QUOTE_LABELS[k][1 if lang == "zh-HK" else 0],
                            "text": _safe(q) if safe else q}
                           for k, q in zip(self.quote_kinds, self.quoted)],
                "can_correct": list(self.can_correct)}


# --------------------------------------------------------------------------------------------------
# fixed wording
# --------------------------------------------------------------------------------------------------

_QUOTE_LABELS = {
    "model_reason": ("The local model said (a quote, not an instruction)", "本機模型講（引述，唔係指示）"),
    "evidence": ("The line I based it on (a quote from the message)", "我根據嘅句子（引述自訊息）"),
    "warning_evidence": ("The part that looked wrong (a quote from the message)", "睇落有問題嘅部分（引述自訊息）"),
}

_TYPE_LABEL = {
    "deadline": ("a deadline", "死線"), "event": ("an optional event", "選擇性活動"),
    "announcement": ("an announcement", "公告"), "opportunity": ("an opportunity", "機會"),
    "noise": ("not important", "唔重要嘅訊息"), "mark": ("a mark or result", "成績或分數"),
}

_UNSURE_ZH = {
    "relative_date": "個日期係由「下星期五」呢類字眼推算出嚟，唔係寫明嘅日期。",
    "no_time": "冇寫時間，所以我當佢係嗰日完結。",
    "low_authority": "唯一來源係學生組織或者不明寄件人。",
    "low_confidence": "我讀嗰陣信心唔高。",
    "conflict": "另一個來源俾咗唔同嘅日期。",
    "mail_warning": "呢封訊息有警告。",
    "moved_by_lower": "日期係被一個地位較低嘅來源改動。",
}

_PROMO_ZH = {
    "promo_keyword_in_title": "標題有宣傳字眼", "marketing_unsub_and_promo_keywords": "佢係宣傳郵件",
    "commercial_sender": "寄件人係商業機構", "promo_density": "內容大部分係宣傳字眼",
}

_NOT_FOUND = ("I can't find a message like that. It may not have been collected yet. "
              "You can look in the Skipped mail list in Settings.",
              "搵唔到呢封訊息，可能仲未收集。你可以喺「設定」嘅 Skipped mail 清單睇下。")


def not_found_text(lang: str = "en") -> str:
    return _NOT_FOUND[1] if lang == "zh-HK" else _NOT_FOUND[0]


def _safe(text: str) -> str:
    return phishing.defang_text(text or "")


def _ident(text: str) -> str:
    return text


def _when(iso: str, time_known: bool, tz: ZoneInfo) -> str:
    local = datetime.fromisoformat(iso).astimezone(tz)
    return local.strftime("%a %d %b %H:%M") if time_known else local.strftime("%a %d %b")


def _fit_band(score: float | None) -> tuple[str, str]:
    s = score or 0.0
    return ("high", "高") if s >= 0.6 else ("medium", "中") if s >= 0.4 else ("low", "低")


# --------------------------------------------------------------------------------------------------
# rendering: sentences from (decision, rule, facts), in English or Cantonese
# --------------------------------------------------------------------------------------------------

def render_sentences(e: Explanation, lang: str = "en", *, safe: bool = False) -> list[str]:
    """The explanation's sentences in `lang` ('en' or 'zh-HK'). Untrusted values are defanged when `safe`."""
    if e.target_kind == "not_found":
        return [_NOT_FOUND[1] if lang == "zh-HK" else _NOT_FOUND[0]]
    zh = lang == "zh-HK"
    q: Callable[[str], str] = _safe if safe else _ident
    f, out = e.facts, []

    def say(en: str, zh_text: str) -> None:
        out.append(zh_text if zh else en)

    if e.decision == "skipped":
        if e.rule == "skip_word":
            w = q(str(f["word"]))
            say(f"I skipped it because it mentions “{w}”, which is on your skip list.",
                f"我 skip 咗佢，因為佢提到「{w}」，而呢個字喺你嘅 skip 名單入面。")
        elif e.rule == "sender_muted":
            n = int(f.get("times", 3))
            say(f"I skipped it because you marked this sender not relevant {n} times.",
                f"我 skip 咗佢，因為你已經 {n} 次標記呢個寄件人唔相關。")
        elif e.rule == "skip_sender":
            s = q(str(f.get("sender", "")))
            say(f"I skipped it because you told me to skip mail from {s}.", f"我 skip 咗佢，因為你叫我 skip 來自 {s} 嘅郵件。")
        elif e.rule == "triage_promo":
            say("The local model judged it mass mail with nothing you must do.",
                "本機模型判斷呢封係群發郵件，冇乜你必須做嘅嘢。")
        elif e.rule == "owner_wrong_skip":
            say("You told me I should not have skipped it, so it goes back to be read at the next collect.",
                "你話我唔應該 skip 佢，所以下次收集會重新讀佢。")
        elif e.rule == "promo_rule":
            code = str(f["code"])
            from secretary.bot.messages import reason_text  # the one wording the Skipped list already uses

            say(f"I skipped it because of {q(reason_text(code))}.",
                f"我 skip 咗佢，原因：{_PROMO_ZH.get(code) or q(code)}。")
        else:
            say(f"I skipped it by the rule “{q(str(f.get('code', e.rule)))}”.",
                f"我按規則「{q(str(f.get('code', e.rule)))}」skip 咗佢。")
        if f.get("injection_text"):
            say("Its subject or text contains words that look like instructions to an AI. I treated them as plain text.",
                "佢嘅標題或內容有似係叫 AI 做嘢嘅字眼，我只當佢係普通文字。")
    elif e.decision == "hidden_by_skip_word":
        w = q(str(f["word"]))
        say(f"It is hidden because it mentions “{w}”, which is on your skip list.",
            f"佢被隱藏，因為佢提到「{w}」，而呢個字喺你嘅 skip 名單入面。")
    elif e.decision == "suspicious":
        say("I held it back because the message contains text that looks like instructions to an AI.",
            "我將佢扣起，因為訊息入面有似係叫 AI 做嘢嘅文字。")
    elif e.decision == "warning":
        if not f.get("warnings"):
            say("There is no open warning on it.", "呢封訊息而家冇未處理嘅警告。")
        sev_zh = {"high": "高", "medium": "中", "low": "低"}
        for sev, reason_en, reason_zh, hosts in f["warnings"]:
            reason = reason_zh if zh else reason_en
            if safe:
                reason = phishing.defang_text(reason, hosts)
            say(f"I flagged it ({sev}): {reason}", f"我標記咗（{sev_zh.get(sev, sev)}）：{reason}")
        if f.get("held"):
            say("Because the warning is high, I held its items back from your lists.", "因為警告級別高，我將佢嘅項目由清單入面扣起。")
    elif e.decision == "urgent":
        if f.get("not_hidden"):
            say("Nothing hides it: it is not on your skip list.", "冇嘢隱藏佢：佢唔喺你嘅 skip 名單入面。")
        due = f.get("due")
        if due is None:
            say("It has no due date, so I do not call it urgent.", "佢冇限期，所以我唔當佢緊急。")
        else:
            hrs = float(f["hours"])
            if hrs < 0:
                say(f"It was due {due}, which has passed.", f"佢嘅限期係 {due}，已經過咗。")
            elif hrs < URGENT_HOURS:
                say(f"It is due {due}, which is within 48 hours.", f"佢嘅限期係 {due}，喺 48 小時內。")
            else:
                say(f"It is due {due}, which is more than 48 hours away, so I do not call it urgent.",
                    f"佢嘅限期係 {due}，仲有超過 48 小時，所以我唔當佢緊急。")
            if not f.get("time_known"):
                say("I assumed the end of the day: no time was given.", "我當佢係嗰日完結：因為冇寫時間。")
    elif e.decision == "opportunity_fit":
        if f.get("band") is None:
            say("There is no opportunity card for it yet.", "佢暫時未有機會卡。")
        else:
            band_en, band_zh = f["band"]
            reason = q(str(f.get("fit_reason") or "general campus opportunity"))
            say(f"It ranks {band_en} because {reason}.", f"佢排名「{band_zh}」，因為 {reason}。")
    else:  # 'type'
        if f.get("not_hidden"):
            say("Nothing hides it: it is not on your skip list.", "冇嘢隱藏佢：佢唔喺你嘅 skip 名單入面。")
        en_label, zh_label = _TYPE_LABEL.get(str(f.get("type")), (str(f.get("type")), str(f.get("type"))))
        say(f"I read it as {en_label}.", f"我將佢理解為{zh_label}。")
        for code in f.get("unsure", []):
            say("I am not fully sure: " + str(uncertainty.REASONS.get(code, code)),
                "我唔係好肯定：" + _UNSURE_ZH.get(code, code))
    return out


def explanation_text(e: Explanation, *, lang: str = "en", safe: bool = False, minimal: bool = False,
                     hint: bool = False) -> str:
    """The reply the owner reads. `safe` defangs untrusted values for Discord. `minimal` names the rule only
    (no title, no quotes). `hint` adds the one line about corrections (Package B)."""
    zh = lang == "zh-HK"
    if e.target_kind == "not_found":
        return _NOT_FOUND[1] if zh else _NOT_FOUND[0]
    if minimal:
        return (f"規則：{e.rule}。請打開桌面版睇邊封訊息同詳情。" if zh
                else f"Rule: {e.rule}. Open the desktop app to see which message and the details.")
    t = _safe(e.title) if safe else e.title
    lines = [(f"關於：「{t}」" if zh else f"About: “{t}”")]
    lines += render_sentences(e, lang, safe=safe)
    for kind, text in zip(e.quote_kinds, e.quoted):
        label = _QUOTE_LABELS[kind][1 if zh else 0]
        lines.append(f"{label}: “{_safe(text) if safe else text}”")
    if hint and CORRECTION_HINTS and (line := _correction_hint(e, zh)):
        lines.append(line)
    return "\n".join(lines)


def _correction_hint(e: Explanation, zh: bool) -> str:
    said = {"wrong_skip": ("you should have kept it", "唔應該 skip"),
            "correct_skip": ("right, skip those", "啱，skip佢"),
            "should_skip": ("this is spam", "唔使理"),
            "retype": ("it's optional", "佢係 optional"),
            "not_phishing": ("it's not phishing", "唔係 phishing")}
    ex = [said[k] for k in e.can_correct if k in said][:2]
    if not ex:
        return ""
    sure = "correct_skip" in e.can_correct  # a skipped mail: the owner may say it was right too
    return (("你可以講：" if sure else "如果唔啱，你可以講：") + "、".join(f"「{z}」" for _, z in ex)) if zh else (
        ("You can say " if sure else "If that's wrong, say ") + " or ".join(f'"{en}"' for en, _ in ex) + ".")


def minimal_text(e: Explanation, *, lang: str = "en") -> str:
    return explanation_text(e, lang=lang, minimal=True)


# --------------------------------------------------------------------------------------------------
# skipped mail
# --------------------------------------------------------------------------------------------------

def _not_found() -> Explanation:
    return Explanation("not_found", None, "", "skipped", "not_found", [_NOT_FOUND[0]], [], [])


def _sender(source_name: str, kind: str) -> str:
    return source_name.split(":", 1)[-1] if kind == "outlook" else kind


def explain_skipped(conn: sqlite3.Connection, raw_item_id: int, *, muted_after: int = 3) -> Explanation:
    row = conn.execute(
        """SELECT r.id, r.title, vault_body(r.id, r.body_text) AS body_text, r.filtered_reason, r.filtered_detail, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id WHERE r.id = ? AND s.kind != 'decoy'""",
        (raw_item_id,)).fetchone()
    if row is None:
        return _not_found()
    reason = row["filtered_reason"]
    quoted: list[str] = []
    kinds: list[str] = []
    facts: dict[str, Any] = {}
    if reason is None:
        label = conn.execute("SELECT verdict FROM triage_label WHERE raw_item_id = ?", (raw_item_id,)).fetchone()
        if label is None or label["verdict"] != "wrong_skip":
            return _not_found()
        rule = "owner_wrong_skip"
    elif reason.startswith("skip:"):
        rule, facts["word"] = "skip_word", reason[5:]
    elif reason == "sender_muted":
        rule, facts["times"] = "sender_muted", muted_after
    elif reason == "skip_sender":
        rule, facts["sender"] = "skip_sender", _sender(row["name"], row["kind"])
    elif reason == "triage:promo":
        rule = "triage_promo"
        if row["filtered_detail"]:
            quoted, kinds = [str(row["filtered_detail"])], ["model_reason"]
    else:
        rule, facts["code"] = "promo_rule", reason
    facts["sender"] = facts.get("sender") or _sender(row["name"], row["kind"])
    facts["injection_text"] = detect_injection(f"{row['title']}\n{row['body_text'] or ''}")
    e = Explanation("skipped_mail", int(row["id"]), row["title"], "skipped", rule, [], quoted,
                    ["wrong_skip", "correct_skip"], kinds, facts)
    return _with_sentences(e)


def _with_sentences(e: Explanation) -> Explanation:
    return Explanation(e.target_kind, e.target_id, e.title, e.decision, e.rule, render_sentences(e, "en"),
                       e.quoted, e.can_correct, e.quote_kinds, e.facts)


# --------------------------------------------------------------------------------------------------
# items
# --------------------------------------------------------------------------------------------------

def _hidden_word(conn: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """The skip word that hides this item from the owner's lists (course items always show)."""
    if row["course"]:
        return None
    verdict = interest_verdict(f"{row['title']}\n{row['evidence_quote']}", load_interests(conn))
    return verdict[1] if verdict and verdict[0] == "skip" else None


def explain_item(conn: sqlite3.Connection, item_id: int, *, now: datetime, tz: ZoneInfo = _HK,
                 aspect: str | None = None) -> Explanation:
    row = conn.execute(
        """SELECT i.*, s.kind AS source_kind, s.name AS source_name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.id = ? AND s.kind != 'decoy'""", (item_id,)).fetchone()
    if row is None:
        return _not_found()
    iid, raw_id = int(row["id"]), int(row["raw_item_id"])
    warnings = _open_warnings(conn, raw_id)
    hidden = _hidden_word(conn, row)
    quoted: list[str] = []
    kinds: list[str] = []
    facts: dict[str, Any] = {"type": row["type"]}
    can = ["retype", "should_skip"]

    held = bool(row["suspicious"])
    if aspect == "skipped" and hidden:
        decision, rule, facts["word"] = "hidden_by_skip_word", "skip_word_hidden", hidden
        can = []
    elif aspect == "warning" or (aspect in (None, "suspicious") and held and warnings):
        decision, rule = "warning", "mail_warning"
        facts["warnings"] = [(w.severity, w.reason_en, w.reason_zh, tuple(w.hosts)) for w in warnings[:4]]
        facts["held"] = held and phishing.has_high(warnings)
        for w in warnings[:4]:
            if w.evidence_line:
                quoted.append(w.evidence_line)
                kinds.append("warning_evidence")
        can = ["not_phishing"]
    elif aspect == "suspicious" or (aspect is None and held):
        decision, rule, can = "suspicious", "injection_text", []
    elif aspect == "urgent":
        decision, rule = "urgent", "due_within_48h"
        facts["time_known"] = bool(row["time_known"])
        if row["due_at"]:
            due = datetime.fromisoformat(row["due_at"])
            facts["due"] = _when(row["due_at"], bool(row["time_known"]), tz)
            facts["hours"] = round((due - now).total_seconds() / 3600, 1)
            rule = "due_within_48h" if facts["hours"] < URGENT_HOURS else "due_later"
        else:
            facts["due"], rule = None, "no_due_date"
    elif aspect == "opportunity":
        decision, rule = "opportunity_fit", "opportunity_fit"
        opp = conn.execute("SELECT fit_score, fit_reason FROM opportunity WHERE item_id = ? ORDER BY id DESC LIMIT 1",
                           (iid,)).fetchone()
        if opp is None:
            facts["band"] = None
        else:
            facts["band"] = _fit_band(opp["fit_score"])
            facts["fit_reason"] = opp["fit_reason"] or "general campus opportunity"
        can = []
    else:
        decision, rule = "type", "item_type"
        facts["not_hidden"] = aspect == "skipped"
        facts["unsure"] = list(uncertainty.assess(conn, iid, tz=tz).codes)[:1]
        if row["evidence_quote"]:
            quoted, kinds = [row["evidence_quote"]], ["evidence"]
    e = Explanation("item", iid, row["title"], decision, rule, [], quoted, can, kinds, facts)
    return _with_sentences(e)


def _open_warnings(conn: sqlite3.Connection, raw_item_id: int) -> list[phishing.MailWarning]:
    from secretary.pipeline import mail_warn

    try:
        return mail_warn.warnings_for_raw(conn, raw_item_id)
    except Exception:  # noqa: BLE001 - a broken re-check must not stop an explanation
        return []


# --------------------------------------------------------------------------------------------------
# finding what the owner means
# --------------------------------------------------------------------------------------------------

Candidate = tuple[str, int, str]  # (target_kind, id, title)


def _best(rows: list[tuple[int, str, str]], tokens: list[str], limit: int) -> list[tuple[int, str]]:
    """Rows (id, title, haystack) tied for the best match covering at least half the tokens, newest first."""
    if not tokens:
        return []
    need = max(1, math.ceil(len(tokens) / 2))
    scored = [(sum(1 for t in tokens if t in hay), rid, title) for rid, title, hay in rows]
    best = max((s for s, _, _ in scored), default=0)
    if best < need:
        return []
    return [(rid, title) for s, rid, title in scored if s == best][:limit]


def find_candidates(conn: sqlite3.Connection, title_hint: str | None, item_id: str | None, *,
                    aspect: str | None, limit: int = MAX_CHOICES) -> list[Candidate]:
    """What the owner may mean, best first. One entry = clear; several = the chat asks 'which one?'.
    Words about skipping or hiding look at skipped mail first, then items; anything else looks at items first."""
    skipped_first = aspect == "skipped"
    search = (_search_skipped, _search_items) if skipped_first else (_search_items, _search_skipped)
    raw_id = str(item_id or "").strip().lstrip("#")
    if raw_id.isdigit():
        for fn in search:
            if found := fn(conn, int(raw_id), None, limit):
                return found
        return []
    for fn in search:
        if found := fn(conn, None, title_hint, limit):
            return found
    return []


def find_target(conn: sqlite3.Connection, title_hint: str | None, item_id: str | None, *,
                aspect: str | None) -> tuple[str, int] | None:
    """The one message the owner means, or None when there is none or it is not clear."""
    found = find_candidates(conn, title_hint, item_id, aspect=aspect)
    return (found[0][0], found[0][1]) if len(found) == 1 else None


def _tokens(title_hint: str | None) -> tuple[list[str], str | None]:
    from secretary.chat.service import _COURSE_RE, _hint_tokens  # lazy: the chat service imports this module

    if not title_hint:
        return [], None
    m = _COURSE_RE.search(title_hint)
    course = "".join(m.group(1).split()).upper() if m else None
    return _hint_tokens(title_hint, course), course


def _search_skipped(conn: sqlite3.Connection, rid: int | None, hint: str | None, limit: int) -> list[Candidate]:
    if rid is not None:
        row = conn.execute(
            "SELECT r.id, r.title FROM raw_item r JOIN source s ON s.id = r.source_id "
            "WHERE r.id = ? AND r.filtered_reason IS NOT NULL AND s.kind != 'decoy'", (rid,)).fetchone()
        return [("skipped_mail", int(row["id"]), row["title"])] if row else []
    tokens, course = _tokens(hint)
    if course:
        tokens = [*tokens, course.lower()]
    rows = conn.execute(
        """SELECT r.id, r.title, s.name FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.filtered_reason IS NOT NULL AND s.kind != 'decoy' ORDER BY r.id DESC LIMIT 400""").fetchall()
    hay = [(int(r["id"]), r["title"], f"{r['title']} {r['name']}".lower().replace(" ", "")) for r in rows]
    tokens = [t.replace(" ", "") for t in tokens]
    return [("skipped_mail", i, t) for i, t in _best(hay, tokens, limit)]


def _search_items(conn: sqlite3.Connection, iid: int | None, hint: str | None, limit: int) -> list[Candidate]:
    if iid is not None:
        row = conn.execute(
            "SELECT i.id, i.title FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id "
            "WHERE i.id = ? AND s.kind != 'decoy'", (iid,)).fetchone()
        return [("item", int(row["id"]), row["title"])] if row else []
    tokens, course = _tokens(hint)
    if not tokens and not course:
        return []
    rows = conn.execute(
        """SELECT i.id, i.title, i.course, r.title AS subject, s.name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.status = 'active' AND s.kind != 'decoy' ORDER BY i.id DESC LIMIT 400""").fetchall()
    if course:
        rows = [r for r in rows if "".join((r["course"] or "").split()).upper() == course]
        if not tokens:
            return [("item", int(r["id"]), r["title"]) for r in rows][:limit] if len(rows) == 1 else []
    hay = [(int(r["id"]), r["title"], f"{r['course'] or ''} {r['title']} {r['subject']} {r['name']}".lower())
           for r in rows]
    return [("item", i, t) for i, t in _best(hay, tokens, limit)]


def explain_candidate(conn: sqlite3.Connection, cand: Candidate, *, now: datetime, tz: ZoneInfo = _HK,
                      aspect: str | None = None) -> Explanation:
    kind, ident, _ = cand
    return explain_skipped(conn, ident) if kind == "skipped_mail" else explain_item(
        conn, ident, now=now, tz=tz, aspect=aspect)


# --------------------------------------------------------------------------------------------------
# "that one": what the owner was last told about (Package B reads this)
# --------------------------------------------------------------------------------------------------

def remember(conn: sqlite3.Connection, kind: str, target_id: int, *, now: datetime) -> None:
    repo.set_setting(conn, LAST_EXPLAINED_KEY, json.dumps(
        {"kind": kind, "id": int(target_id), "at": now.astimezone(timezone.utc).isoformat(timespec="seconds")}))


def last_explained(conn: sqlite3.Connection, *, now: datetime) -> tuple[str, int] | None:
    """(kind, id) of the message explained in the last 15 minutes, or None."""
    raw = repo.get_setting(conn, LAST_EXPLAINED_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        at = datetime.fromisoformat(data["at"])
        if timedelta(0) <= now - at <= timedelta(minutes=LAST_EXPLAINED_MINUTES):
            return str(data["kind"]), int(data["id"])
    except (ValueError, KeyError, TypeError):
        pass
    return None
