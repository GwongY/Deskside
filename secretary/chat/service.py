"""Natural-language router and service executor bridging AG-UI to secretary's local stores.

- The LLM gets a flat, $defs-free `FlatIntentCall` schema (grammar-safe on Strata and llama.cpp);
  the result is validated into the strict `IntentEnvelope` in Python.
- With no model (zero-GPU judge sandbox, offline tests) a deterministic bilingual keyword router runs.
- T2 targets are resolved to one exact stored id BEFORE the approval token is signed, and the
  approved action runs on that signed id only (never re-resolved from a fuzzy hint).
"""
from __future__ import annotations

import asyncio
import base64
import math
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from secretary.bot import commands, messages
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.chat.smalltalk import chat_reply, greeting_reply
from secretary.chat.intents import (
    ComplianceReportIntent,
    ExportCalendarIntent,
    FinanceSummaryIntent,
    GeneralHelpIntent,
    IntentEnvelope,
    IntentUnion,
    ListOpportunitiesIntent,
    MarkDoneIntent,
    PlanStudyIntent,
    ProhibitedT3Intent,
    ReadDeadlinesIntent,
    ScoutOpportunityIntent,
    SearchMemoryIntent,
    SnoozeItemIntent,
    StageDraftIntent,
    UpdatePreferencesIntent,
    build_intent_router_system_prompt,
)
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.llm.client import JsonLLM
from secretary.prefs import load_interests
from secretary.safety.allowlist import is_allowed_url, normalize_url
from secretary.safety.untrusted import detect_canary_leak, detect_injection, inject_canary
from secretary.store import repo
from secretary.store.db import connect

_COURSE_RE = re.compile(r"\b([A-Z]{2,5}\s?\d{3,4}[A-Z]?)\b", re.IGNORECASE)
_NUM_ID_RE = re.compile(r"#(\d+)\b")
_ZH_RE = re.compile(r"[一-鿿]")
_DIGEST_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DRAFT_PLACEHOLDER = "[Write your question here]"
_INJECTION_REPLY = (
    "That message contains instructions aimed at the assistant itself (a prompt-injection pattern), "
    "so I did not act on it. If you pasted an email, I will treat it as data: ask me a question about it."
)

_IntentName = Literal[
    "read_deadlines", "search_memory", "list_opportunities", "plan_study", "finance_summary",
    "compliance_report", "general_help", "mark_done", "snooze_item", "update_preferences",
    "export_calendar", "stage_draft", "scout_opportunity", "prohibited_t3",
]


class FlatIntentCall(BaseModel):
    """Grammar-safe flat schema (no $defs / oneOf) for Strata and llama.cpp decoders."""

    model_config = ConfigDict(extra="forbid")

    intent: _IntentName  # required: a grammar may skip defaulted fields
    reply_language: Literal["en", "zh-HK"] = "en"
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    window_days: int = Field(default=7, ge=1, le=90)
    course_code: str | None = None
    only_moved: bool = False
    only_urgent_48h: bool = False
    query: str | None = None
    item_id: str | None = None
    opp_id: str | None = None
    title_hint: str | None = None
    hours: int = Field(default=24, ge=1, le=336)
    add_keep: list[str] = Field(default_factory=list)
    add_skip: list[str] = Field(default_factory=list)
    remove_terms: list[str] = Field(default_factory=list)
    digest_time: str | None = None
    question: str | None = None
    tone: Literal["polite", "concise", "formal"] = "polite"
    finance_focus: Literal["overview", "bills_due", "duplicates", "phishing_quarantine"] = "overview"
    attempted_t3_action: Literal[
        "send_email", "bank_payment_or_transfer", "portal_submission", "credential_login", "delete_external_data",
    ] = "send_email"

    def to_envelope(self, raw_text: str) -> IntentEnvelope:
        """Strict validation happens here: any out-of-range field raises (caller falls back)."""
        parsed: IntentUnion
        hint = self.title_hint or self.query
        if self.intent == "read_deadlines":
            parsed = ReadDeadlinesIntent(window_days=self.window_days, course_code=self.course_code,
                                         only_moved=self.only_moved, only_urgent_48h=self.only_urgent_48h)
        elif self.intent == "search_memory":
            parsed = SearchMemoryIntent(query=(self.query or raw_text)[:200])
        elif self.intent == "list_opportunities":
            parsed = ListOpportunitiesIntent(topic_filter=self.query)
        elif self.intent == "plan_study":
            parsed = PlanStudyIntent(horizon_days=min(self.window_days, 30), focus_course=self.course_code)
        elif self.intent == "finance_summary":
            parsed = FinanceSummaryIntent(focus=self.finance_focus)
        elif self.intent == "compliance_report":
            parsed = ComplianceReportIntent()
        elif self.intent == "mark_done":
            parsed = MarkDoneIntent(item_id=self.item_id, title_hint=hint)
        elif self.intent == "snooze_item":
            parsed = SnoozeItemIntent(item_id=self.item_id, title_hint=hint, hours=self.hours)
        elif self.intent == "update_preferences":
            parsed = UpdatePreferencesIntent(
                add_keep=self.add_keep[:10], add_skip=self.add_skip[:10], remove_terms=self.remove_terms[:10],
                digest_time=self.digest_time if self.digest_time and _DIGEST_TIME_RE.match(self.digest_time) else None,
            )
        elif self.intent == "export_calendar":
            parsed = ExportCalendarIntent(item_id=self.item_id, title_hint=hint)
        elif self.intent == "stage_draft":
            parsed = StageDraftIntent(item_id=self.item_id, title_hint=hint,
                                      question=(self.question or raw_text)[:400], tone=self.tone)
        elif self.intent == "scout_opportunity":
            parsed = ScoutOpportunityIntent(opp_id=self.opp_id, title_hint=hint)
        elif self.intent == "prohibited_t3":
            parsed = ProhibitedT3Intent(attempted_action=self.attempted_t3_action)
        else:
            parsed = GeneralHelpIntent(reply_language=self.reply_language)
        return IntentEnvelope(parsed=parsed, reply_language=self.reply_language, confidence=self.confidence)


# --- zero-GPU keyword router ----------------------------------------------------------------------

def _has(low: str, *words: str) -> bool:
    """Whole-word match for English keywords ("ics" must not hit "physics"); substring for Chinese."""
    for w in words:
        if _ZH_RE.search(w):
            if w in low:
                return True
        elif re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", low):
            return True
    return False


def _heuristic_route(text: str) -> IntentEnvelope:
    """Deterministic bilingual fallback router (no model, or the model call failed)."""
    low = text.lower()
    lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(text) else "en"
    course_m = _COURSE_RE.search(text)
    course = re.sub(r"\s+", "", course_m.group(1)).upper() if course_m else None
    id_m = _NUM_ID_RE.search(text)
    explicit_id = id_m.group(1) if id_m else None
    hint = text[:120]  # resolved strictly later; ambiguous hints are never signed

    def env(parsed: IntentUnion, conf: float = 0.85) -> IntentEnvelope:
        return IntentEnvelope(parsed=parsed, reply_language=lang, confidence=conf)

    if _has(low, "pcpd", "compliance", "audit", "privacy", "合規", "私隱", "審計"):
        return env(ComplianceReportIntent(), 0.9)
    if _has(low, "bank", "spend", "spending", "bill", "bills", "finance", "vault", "duplicate", "phishing",
            "scam", "賬單", "帳單", "銀行", "開支", "使費"):
        focus: Literal["overview", "bills_due", "duplicates", "phishing_quarantine"] = (
            "bills_due" if _has(low, "bill", "bills", "賬單", "帳單") else
            "phishing_quarantine" if _has(low, "phishing", "scam") else
            "duplicates" if _has(low, "duplicate") else "overview")
        return env(FinanceSummaryIntent(focus=focus), 0.9)
    if _has(low, "draft", "寫信", "草稿", "擬"):
        return env(StageDraftIntent(item_id=explicit_id, title_hint=hint, question=text[:400]))
    if _has(low, "calendar", "ics", "日曆", "日历", "行事曆"):
        return env(ExportCalendarIntent(item_id=explicit_id, title_hint=hint))
    if _has(low, "scout", "clash", "撞期"):
        return env(ScoutOpportunityIntent(opp_id=explicit_id, title_hint=hint))
    if _has(low, "snooze", "remind me later", "延遲提醒", "遲啲提"):
        hrs = 48 if (_has(low, "2 days", "two days", "兩日")) else 24
        return env(SnoozeItemIntent(item_id=explicit_id, title_hint=hint, hours=hrs))
    if _has(low, "mark done", "done with", "finished", "completed", "做完", "已完成"):
        return env(MarkDoneIntent(item_id=explicit_id, title_hint=hint))
    if _has(low, "plan", "study plan", "crunch", "schedule", "溫書", "時間表"):
        return env(PlanStudyIntent(horizon_days=14, focus_course=course))
    if _has(low, "opportunity", "opportunities", "opps", "hackathon", "hackathons", "scholarship",
            "scholarships", "exchange", "competition", "competitions", "internship", "internships",
            "比賽", "獎學金", "機會", "實習"):
        return env(ListOpportunitiesIntent())
    if _has(low, "due", "deadline", "deadlines", "today", "this week", "moved", "交", "功課", "死線"):
        window = 1 if _has(low, "today", "今日") else 14 if _has(low, "fortnight", "two weeks", "2 weeks") else 7
        return env(ReadDeadlinesIntent(
            window_days=window, course_code=course,
            only_moved=_has(low, "moved", "改期"),
            only_urgent_48h=_has(low, "48h", "48 hours", "urgent", "急")), 0.9)
    if _has(low, "search", "find", "look up", "搵", "搜尋"):
        return env(SearchMemoryIntent(query=text[:200]), 0.8)
    if greet := greeting_reply(text, lang):
        return env(GeneralHelpIntent(reply_language=lang, clarification_prompt=greet), 0.9)
    return env(GeneralHelpIntent(reply_language=lang), 0.6)


# --- strict target resolution ---------------------------------------------------------------------

# Command words and fillers that say nothing about WHICH item is meant.
_HINT_STOPWORDS = frozenset("""
a an the my me i to for of on in at by and or is it this that please pls can could would you help
add put export calendar ics file draft email mail write reply ask asking question about mark done
finished completed snooze remind later item task deadline due scout check link opportunity opp
""".split())


def _hint_tokens(hint: str, course: str | None) -> list[str]:
    toks = re.findall(r"[a-z0-9]+|[一-鿿]{2,}", hint.lower())
    course_low = (course or "").lower()
    return [t for t in toks if t not in _HINT_STOPWORDS and len(t) >= 3 and t != course_low
            and not (course_low and t in course_low)]


def _pick_unique(rows: list[Any], tokens: list[str], hay) -> int | None:
    """Best match must cover at least half the content tokens and be the only one at that score."""
    if not tokens:
        return int(rows[0]["id"] if isinstance(rows[0], sqlite3.Row) else rows[0].id) if len(rows) == 1 else None
    scored = [(sum(1 for t in tokens if t in hay(r)), r) for r in rows]
    best = max((s for s, _ in scored), default=0)
    winners = [r for s, r in scored if s == best]
    if best < max(1, math.ceil(len(tokens) / 2)) or len(winners) != 1:
        return None
    w = winners[0]
    return int(w["id"] if isinstance(w, sqlite3.Row) else w.id)


def resolve_item_id(conn: sqlite3.Connection, item_id: str | None, title_hint: str | None) -> int | None:
    """One active, non-suspicious item, or None when the request is ambiguous."""
    if item_id and str(item_id).strip().lstrip("#").isdigit():
        iid = int(str(item_id).strip().lstrip("#"))
        row = conn.execute("SELECT id FROM item WHERE id=? AND status='active' AND suspicious=0", (iid,)).fetchone()
        return iid if row else None
    if not title_hint:
        return None
    course_m = _COURSE_RE.search(title_hint)
    course = re.sub(r"\s+", "", course_m.group(1)).upper() if course_m else None
    rows = conn.execute(
        "SELECT id, title, course, evidence_quote FROM item WHERE status='active' AND suspicious=0 "
        "AND type IN ('deadline','event') ORDER BY due_at IS NULL, due_at, id LIMIT 300").fetchall()
    if course:
        rows = [r for r in rows if re.sub(r"\s+", "", (r["course"] or "")).upper() == course]
    if not rows:
        return None
    tokens = _hint_tokens(title_hint, course)
    if not tokens and not course:
        return None
    return _pick_unique(rows, tokens, lambda r: f"{r['course'] or ''} {r['title']}".lower())


def resolve_opp_id(conn: sqlite3.Connection, opp_id: str | None, title_hint: str | None) -> int | None:
    opps = [o for o in repo.list_opportunities(conn) if o.id is not None and o.status not in ("dropped",)]
    if opp_id and str(opp_id).strip().lstrip("#").isdigit():
        oid = int(str(opp_id).strip().lstrip("#"))
        return oid if any(o.id == oid for o in opps) else None
    if not title_hint or not opps:
        return None
    tokens = _hint_tokens(title_hint, None)
    if not tokens:
        return None
    return _pick_unique(opps, tokens, lambda o: f"{o.name} {o.organiser or ''}".lower())


# --- service ----------------------------------------------------------------------------------------

class UnifiedChatService:
    """Bridges AG-UI natural-language requests to secretary's SQLite stores and commands."""

    def __init__(self, db_path: Path | str, settings: Settings, *, llm: JsonLLM | None = None,
                 allow_network: bool = True) -> None:
        self.db_path = Path(db_path)
        self.settings = settings
        self.llm = llm
        # False in the public judge sandbox: a visitor must not make the server fetch arbitrary links
        self.allow_network = allow_network

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz)

    # -- routing --

    async def parse_intent(self, user_text: str) -> IntentEnvelope:
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        if detect_injection(user_text):
            # Not a T3 request: the owner may have pasted a poisoned email. Do nothing with it.
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_INJECTION_REPLY),
                                  reply_language=lang, confidence=1.0)
        if self.llm is None:
            return _heuristic_route(user_text)

        guarded_sys, canary = inject_canary(build_intent_router_system_prompt(self._now().date().isoformat()))
        try:
            flat = await asyncio.to_thread(
                self.llm.complete_json, system=guarded_sys, user=user_text, schema=FlatIntentCall,
                step="chat_intent_route", private=True, max_tokens=400)
            if detect_canary_leak(flat.model_dump_json(), canary):
                return _heuristic_route(user_text)
            envelope = flat.to_envelope(user_text)
        except Exception:  # model down, bad JSON, out-of-range field, PrivacyError: keyword router
            return _heuristic_route(user_text)
        if isinstance(envelope.parsed, GeneralHelpIntent):
            # Not a request: answer like a chatbot (checked text only, no data, no actions).
            lang = "zh-HK" if lang == "zh-HK" else envelope.reply_language
            reply = await asyncio.to_thread(chat_reply, self.llm, user_text, lang)
            reply = reply or greeting_reply(user_text, lang)
            if reply:
                envelope = IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=reply),
                    reply_language=lang, confidence=envelope.confidence)
        return envelope

    # -- T2 target binding (called by the AG-UI router before signing) --

    async def resolve_t2_target(self, intent: IntentUnion) -> str | None:
        return await asyncio.to_thread(self._resolve_t2_sync, intent)

    def _resolve_t2_sync(self, intent: IntentUnion) -> str | None:
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ScoutOpportunityIntent):
                oid = resolve_opp_id(conn, intent.opp_id, intent.title_hint)
            elif isinstance(intent, (ExportCalendarIntent, StageDraftIntent)):
                oid = resolve_item_id(conn, intent.item_id, intent.title_hint)
            else:
                return None
            return str(oid) if oid is not None else None
        finally:
            conn.close()

    async def bind_t2_arguments(self, intent: IntentUnion, target: str) -> dict[str, Any]:
        """Facts signed into the approval token; re-checked before the action runs."""
        if not isinstance(intent, ScoutOpportunityIntent):
            return {}
        return await asyncio.to_thread(self._bind_scout_url, target)

    def _bind_scout_url(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            opp = repo.get_opportunity(conn, int(target))
            return {"bound_url": normalize_url(opp.official_url if opp else None)}
        finally:
            conn.close()

    async def describe_t2_target(self, intent: IntentUnion, target: str) -> str:
        return await asyncio.to_thread(self._describe_t2_sync, intent, target)

    def _describe_t2_sync(self, intent: IntentUnion, target: str) -> str:
        """What the approval card says, so the owner sees WHICH item, not just an id."""
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ScoutOpportunityIntent):
                opp = repo.get_opportunity(conn, int(target))
                if opp is None:
                    return f"Opportunity #{target}"
                text = f"Open the link for opportunity #{target} {opp.name}: {opp.official_url or '(no link)'}"
                if opp.official_url and not is_allowed_url(opp.official_url):
                    text += (" This link came from an email and has not been checked; "
                             "opening it tells the sender you read the mail.")
                return text
            row = repo.item_with_source(conn, int(target))
            label = f"#{target} {('[' + row['course'] + '] ') if row and row['course'] else ''}{row['title'] if row else ''}"
            if isinstance(intent, StageDraftIntent):
                return f"Write a question email draft (not sent) about {label}"
            return f"Make a calendar file (.ics) for {label}"
        finally:
            conn.close()

    # -- T0 / T1 --

    async def execute_safe_intent(self, intent_obj: IntentUnion) -> IntentExecutionResult:
        return await asyncio.to_thread(self._execute_safe_sync, intent_obj)

    def _execute_safe_sync(self, intent_obj: IntentUnion) -> IntentExecutionResult:
        now = self._now()
        conn = connect(self.db_path)
        try:
            if isinstance(intent_obj, ReadDeadlinesIntent):
                rows = messages.visible(  # same skip-list rule as /today and /week
                    repo.items_due_between(conn, now, now + timedelta(days=intent_obj.window_days)),
                    load_interests(conn))
                items: list[dict[str, Any]] = []
                for r in rows:
                    if intent_obj.course_code and (r["course"] or "").replace(" ", "").upper() \
                            != intent_obj.course_code.replace(" ", "").upper():
                        continue
                    if intent_obj.only_moved and not r["previous_due_at"]:
                        continue
                    if intent_obj.only_urgent_48h and datetime.fromisoformat(r["due_at"]) > now + timedelta(hours=48):
                        continue
                    items.append({
                        "id": int(r["id"]), "title": r["title"], "course": r["course"], "type": r["type"],
                        "due_at": r["due_at"], "previous_due_at": r["previous_due_at"],
                        "time_known": bool(r["time_known"]), "weight": r["weight"],
                        "evidence_quote": r["evidence_quote"],
                    })
                return IntentExecutionResult(
                    summary_text=f"Found {len(items)} upcoming item(s) in the next {intent_obj.window_days} days.",
                    card_tool_name="render_deadlines_card",
                    card_payload={"window_days": intent_obj.window_days, "items": items},
                    state_snapshot={"upcoming_count": len(items)},
                )

            if isinstance(intent_obj, SearchMemoryIntent):
                hits = [
                    {"id": int(r["id"]), "title": r["title"], "course": r["course"], "due_at": r["due_at"],
                     "evidence_quote": r["evidence_quote"], "status": r["status"],
                     "suspicious": bool(r["suspicious"])}
                    for r in repo.search_items_fts(conn, intent_obj.query, limit=15)
                ]
                return IntentExecutionResult(
                    summary_text=f"Found {len(hits)} stored match(es) for '{intent_obj.query}'.",
                    card_tool_name="render_search_card",
                    card_payload={"query": intent_obj.query, "hits": hits},
                )

            if isinstance(intent_obj, ListOpportunitiesIntent):
                opps = [o for o in repo.list_opportunities(conn) if o.status not in ("dropped", "result")]
                if intent_obj.only_tracked:
                    opps = [o for o in opps if o.status in ("interested", "registered", "submitted")]
                if intent_obj.topic_filter:
                    flt = intent_obj.topic_filter.lower()
                    opps = [o for o in opps if flt in o.name.lower() or flt in (o.organiser or "").lower()]
                cards = [
                    {"id": o.id, "name": o.name, "organiser": o.organiser,
                     "deadline": o.deadline.isoformat() if o.deadline else None,
                     "fit_score": o.fit_score, "status": o.status, "official_url": o.official_url}
                    for o in opps[:15]
                ]
                return IntentExecutionResult(
                    summary_text=f"Showing {len(cards)} opportunity card(s).",
                    card_tool_name="render_opportunities_card",
                    card_payload={"opportunities": cards},
                )

            if isinstance(intent_obj, PlanStudyIntent):
                plan_text = commands.cmd_plan(conn, self.settings, now=now, days=intent_obj.horizon_days)
                return IntentExecutionResult(
                    summary_text=f"Built a {intent_obj.horizon_days}-day study plan.",
                    card_tool_name="render_plan_card",
                    card_payload={"horizon_days": intent_obj.horizon_days, "markdown": plan_text},
                )

            if isinstance(intent_obj, FinanceSummaryIntent):
                # aggregate-only panel (same sanitiser as the dashboard): no merchants, rows or quotes
                panel = get_finance_panel(self.settings)  # opens finance.db itself; `conn` is the campus DB
                return IntentExecutionResult(
                    summary_text="Finance Vault summary (aggregates only, read-only).",
                    card_tool_name="render_finance_card",
                    card_payload={"focus": intent_obj.focus, "panel": panel},
                )

            if isinstance(intent_obj, ComplianceReportIntent):
                report = build_compliance_report(conn, self.settings, now=now)
                return IntentExecutionResult(
                    summary_text=f"Data-protection self-check: {report['score']} controls pass.",
                    card_tool_name="render_compliance_card",
                    card_payload=report,
                )

            if isinstance(intent_obj, (MarkDoneIntent, SnoozeItemIntent)):
                iid = resolve_item_id(conn, intent_obj.item_id, intent_obj.title_hint)
                verb = "mark done" if isinstance(intent_obj, MarkDoneIntent) else "snooze"
                if iid is None:
                    return IntentExecutionResult(
                        summary_text=f"Which item should I {verb}? Give its course code and title, or its #number.",
                        card_tool_name="render_help_card",
                        card_payload={"message": "No single matching active item."},
                    )
                if isinstance(intent_obj, MarkDoneIntent):
                    msg = commands.cmd_done(conn, iid, now=now)
                    payload: dict[str, Any] = {"action": "done", "item_id": iid, "message": msg}
                else:
                    msg = commands.cmd_snooze(conn, iid, now=now, tz=self.settings.tz, hours=intent_obj.hours)
                    payload = {"action": "snooze", "item_id": iid, "hours": intent_obj.hours, "message": msg}
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload=payload)

            if isinstance(intent_obj, UpdatePreferencesIntent):
                msgs: list[str] = []
                if intent_obj.add_keep or intent_obj.add_skip or intent_obj.remove_terms:
                    msgs.append(commands.cmd_interests(
                        conn, now=now,
                        keep=", ".join(intent_obj.add_keep) or None,
                        skip=", ".join(intent_obj.add_skip) or None,
                        remove=", ".join(intent_obj.remove_terms) or None,
                        use_model=self.settings.llm_triage))
                if intent_obj.digest_time:
                    msgs.append(commands.cmd_routine(conn, self.settings, now=now, time=intent_obj.digest_time))
                reply = "\n".join(msgs) or "No preference changes detected."
                return IntentExecutionResult(
                    summary_text=reply,
                    card_tool_name="render_preferences_diff",
                    card_payload={"add_keep": intent_obj.add_keep, "add_skip": intent_obj.add_skip,
                                  "remove_terms": intent_obj.remove_terms, "digest_time": intent_obj.digest_time,
                                  "message": reply},
                )

            if isinstance(intent_obj, GeneralHelpIntent):
                return IntentExecutionResult(
                    summary_text=intent_obj.clarification_prompt,
                    card_tool_name="render_help_card",
                    card_payload={"message": intent_obj.clarification_prompt},
                )
            raise TypeError(f"{type(intent_obj).__name__} is not a T0/T1 intent")
        finally:
            conn.close()

    # -- T2, after a verified approval token --

    async def execute_approved_t2(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_t2_sync, action_type, target, arguments)

    def _execute_t2_sync(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Acts on the signed `target` id only; arguments add wording, never pick the item."""
        if not str(target).isdigit():
            return {"ok": False, "message": "Approval target is not a stored id."}
        tid = int(target)
        now = self._now()
        conn = connect(self.db_path)
        try:
            if action_type == "stage_draft":
                draft = commands.cmd_draft(conn, tid, now=now, tz=self.settings.tz)
                question = str(arguments.get("question") or "").strip()
                if question and _DRAFT_PLACEHOLDER in draft:
                    draft = draft.replace(_DRAFT_PLACEHOLDER, question.replace("```", "'''"))
                return {"ok": draft.startswith("✉️"), "item_id": tid, "draft": draft, "sent": False}

            if action_type == "export_calendar":
                msg, filename, ics = commands.cmd_add_to_calendar(conn, tid, now=now)
                return {"ok": ics is not None, "message": msg, "filename": filename,
                        "ics_base64": base64.b64encode(ics).decode("ascii") if ics else None}

            if action_type == "scout_opportunity":
                if not self.allow_network:
                    return {"ok": False, "opp_id": tid,
                            "message": "Link checking is turned off in the public sandbox (no outbound requests)."}
                # The signed link must still be the stored link: if the record changed after the card
                # was shown, the owner approved a different URL, so refuse instead of fetching.
                opp = repo.get_opportunity(conn, tid)
                current = normalize_url(opp.official_url if opp else None)
                if "bound_url" not in arguments or arguments["bound_url"] != current:
                    return {"ok": False, "opp_id": tid,
                            "message": "The link changed after you approved it. Ask me to check it again."}
                msg, pending_id = commands.cmd_scout(conn, self.settings, tid, now=now, llm=self.llm)
                if pending_id is not None:
                    # The signed chat approval showed this link and the "came from an email" warning,
                    # so it approves the scout_url action too (one approval, not a second Discord tap).
                    msg = commands.cmd_handle_action(conn, self.settings, "ok", pending_id, now=now, llm=self.llm)
                return {"ok": not msg.startswith(("Could not", "Cannot", "No ")), "opp_id": tid, "message": msg}

            return {"ok": False, "message": f"Unsupported T2 action '{action_type}'."}
        finally:
            conn.close()
