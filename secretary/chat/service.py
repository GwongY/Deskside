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
from secretary.chat.agui_stream import IntentExecutionResult, SendPreparation
from secretary.chat.smalltalk import chat_reply, greeting_reply
from secretary.chat.study_commands import detect_study_command
from secretary.chat.suggest import did_you_mean, suggest_prompts
from secretary.chat.intents import (
    ComplianceReportIntent,
    ExportCalendarIntent,
    ExportStudyPlanIntent,
    FinanceSummaryIntent,
    GeneralHelpIntent,
    IntentEnvelope,
    IntentUnion,
    ListOpportunitiesIntent,
    MarkDoneIntent,
    PlanStudyIntent,
    ProhibitedT3Intent,
    ReadDeadlinesIntent,
    SaveContactIntent,
    ScoutOpportunityIntent,
    SearchMemoryIntent,
    SendEmailIntent,
    SetEffortIntent,
    SnoozeItemIntent,
    StudyBlockStatusIntent,
    StageDraftIntent,
    UpdatePreferencesIntent,
    UpdateStudyPrefsIntent,
    build_intent_router_system_prompt,
    detect_save_contact,
    detect_send_request,
)
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.llm.client import JsonLLM
from secretary.pipeline.send_mail import (
    EMAIL_RE,
    MAX_RECIPIENTS,
    EmailValidationError,
    MailClient,
    OutgoingEmail,
    OutlookComClient,
    deliver,
    is_plain_address,
)
from secretary.pipeline import study_flow
from secretary.prefs import describe_study_prefs, load_interests, update_study_prefs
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
    "export_calendar", "stage_draft", "scout_opportunity", "send_email", "prohibited_t3",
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
        "bank_payment_or_transfer", "portal_submission", "credential_login", "delete_external_data",
    ] = "portal_submission"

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
        elif self.intent == "send_email":
            # no recipient field on purpose: recipients come from the owner's text, not the model
            parsed = SendEmailIntent(item_id=self.item_id, title_hint=hint,
                                     question=(self.question or raw_text)[:400])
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


_QUESTION_SPLIT = re.compile(r"(?<![Cc][Cc]):\s")  # "about #12: can I ...", but not "cc: a@b"
_CC_TAIL = re.compile(rf"\bcc\b:?\s*(?:{EMAIL_RE.pattern}[\s,;]*(?:and\s+)?)+", re.IGNORECASE)


def _send_hint(text: str) -> str:
    """What the email is about: the part before the question, without addresses."""
    head = _QUESTION_SPLIT.split(text, maxsplit=1)[0]
    return re.sub(r"\s+", " ", EMAIL_RE.sub(" ", head)).strip()[:120]


def _send_intent_from_text(text: str, explicit_id: str | None) -> SendEmailIntent:
    return SendEmailIntent(item_id=explicit_id, title_hint=_send_hint(text) or None,
                           question=text[:400])


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _owner_question(user_text: str, model_question: str | None) -> str:
    """The question line of the email, always the owner's own words.

    The model's `question` is used only if it appears verbatim in the owner's message; otherwise
    the text after "...:" (or the whole message) is used, so the model never writes outbound text."""
    q = (model_question or "").strip()
    if q and _norm(q) in _norm(user_text) and _norm(q) != _norm(user_text):
        out = q
    else:
        parts = _QUESTION_SPLIT.split(user_text, maxsplit=1)
        out = parts[1] if len(parts) == 2 and parts[1].strip() else user_text
    out = _CC_TAIL.sub(" ", out)
    return out.strip()[:1500]


def _one_line(text: str, limit: int) -> str:
    """Mail-derived text (item title, course) in a header or body line: no control characters."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"\s+", " ", text or "")).strip()[:limit]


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

    if _has(low, "pcpd", "pdpo", "compliance", "audit", "privacy", "data protection", "data-protection",
            "合規", "私隱", "審計", "資料保障"):
        return env(ComplianceReportIntent(), 0.9)
    if _has(low, "bank", "spend", "spending", "bill", "bills", "finance", "vault", "duplicate", "phishing",
            "scam", "賬單", "帳單", "銀行", "開支", "使費"):
        focus: Literal["overview", "bills_due", "duplicates", "phishing_quarantine"] = (
            "bills_due" if _has(low, "bill", "bills", "賬單", "帳單") else
            "phishing_quarantine" if _has(low, "phishing", "scam") else
            "duplicates" if _has(low, "duplicate") else "overview")
        return env(FinanceSummaryIntent(focus=focus), 0.9)
    if detect_send_request(text):
        return env(_send_intent_from_text(text, explicit_id))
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
        two_weeks = _has(low, "fortnight", "two weeks", "2 weeks", "14 days", "兩個星期", "兩星期")
        return env(PlanStudyIntent(horizon_days=14 if two_weeks else 7, focus_course=course))
    if _has(low, "opportunity", "opportunities", "opps", "hackathon", "hackathons", "scholarship",
            "scholarships", "exchange", "competition", "competitions", "internship", "internships",
            "比賽", "獎學金", "機會", "實習"):
        return env(ListOpportunitiesIntent())
    if _has(low, "due", "deadline", "deadlines", "today", "this week", "moved", "交", "功課", "死線"):
        # "next week" must reach the end of next week, so it gets the 14-day window
        window = 1 if _has(low, "today", "今日") else 14 if _has(
            low, "fortnight", "two weeks", "2 weeks", "next week", "下星期", "下個星期", "下週", "下周") else 7
        return env(ReadDeadlinesIntent(
            window_days=window, course_code=course,
            only_moved=_has(low, "moved", "改期"),
            only_urgent_48h=_has(low, "48h", "48 hours", "urgent", "急")), 0.9)
    if _has(low, "search", "find", "look up", "搵", "搜尋"):
        sources: list[Literal["mail", "lms", "notes"]] = ["mail", "lms"]
        if _has(low, "note", "notes", "筆記"):
            sources.append("notes")
        return env(SearchMemoryIntent(query=text[:200], sources=sources), 0.8)
    if greet := greeting_reply(text, lang):
        return env(GeneralHelpIntent(reply_language=lang, clarification_prompt=greet), 0.9)
    # Nothing matched: offer the nearest known phrasings (fixed list, never the student's own text)
    near = suggest_prompts(text, lang)
    if near:
        return env(GeneralHelpIntent(reply_language=lang, clarification_prompt=did_you_mean(near, lang),
                                     suggestions=near), 0.6)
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
                 allow_network: bool = True, mail_client: MailClient | None = None) -> None:
        self.db_path = Path(db_path)
        self.settings = settings
        self.llm = llm
        # False in the public judge sandbox: a visitor must not make the server fetch arbitrary
        # links or send email
        self.allow_network = allow_network
        self._mail_client = mail_client  # tests pass a fake; None -> classic Outlook over COM

    def mail_client(self) -> MailClient:
        return self._mail_client or OutlookComClient()

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz)

    # -- routing --

    async def parse_intent(self, user_text: str) -> IntentEnvelope:
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        if detect_injection(user_text):
            # Not a T3 request: the owner may have pasted a poisoned email. Do nothing with it.
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_INJECTION_REPLY),
                                  reply_language=lang, confidence=1.0)
        contact = detect_save_contact(user_text)  # owner's own command; never model-built
        if contact is not None:
            return IntentEnvelope(parsed=contact, reply_language=lang, confidence=1.0)
        study = detect_study_command(user_text)  # owner's own words; hours and times never model-built
        if study is not None:
            return IntentEnvelope(parsed=study, reply_language=lang, confidence=1.0)
        envelope = await self._route(user_text)
        if detect_send_request(user_text) and not isinstance(envelope.parsed, SendEmailIntent):
            # A clear "email X ..." request stays a send request whatever the model said; keep the
            # model's item pointer if it found one.
            p = envelope.parsed
            id_m = _NUM_ID_RE.search(user_text)
            envelope = IntentEnvelope(parsed=SendEmailIntent(
                item_id=getattr(p, "item_id", None) or (id_m.group(1) if id_m else None),
                title_hint=getattr(p, "title_hint", None) or _send_hint(user_text) or None,
                question=user_text[:400]), reply_language=lang, confidence=envelope.confidence)
        return envelope

    async def _route(self, user_text: str) -> IntentEnvelope:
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
        if isinstance(envelope.parsed, GeneralHelpIntent) and not detect_send_request(user_text):
            # Not a request: answer like a chatbot (checked text only, no data, no actions).
            lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else envelope.reply_language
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
            if isinstance(intent, ExportStudyPlanIntent):
                pid = intent.plan_id or study_flow.latest_proposed_plan_id(conn, now=self._now())
                plan = repo.get_study_plan(conn, pid) if pid else None
                return str(pid) if plan is not None and plan["status"] == "proposed" else None
            if isinstance(intent, ScoutOpportunityIntent):
                oid = resolve_opp_id(conn, intent.opp_id, intent.title_hint)
            elif isinstance(intent, (ExportCalendarIntent, StageDraftIntent, SendEmailIntent)):
                oid = resolve_item_id(conn, intent.item_id, intent.title_hint)
            else:
                return None
            return str(oid) if oid is not None else None
        finally:
            conn.close()

    async def bind_t2_arguments(self, intent: IntentUnion, target: str) -> dict[str, Any]:
        """Facts signed into the approval token; re-checked before the action runs."""
        if isinstance(intent, ExportStudyPlanIntent):
            return await asyncio.to_thread(self._bind_study_plan, target)
        if not isinstance(intent, ScoutOpportunityIntent):
            return {}
        return await asyncio.to_thread(self._bind_scout_url, target)

    def _bind_study_plan(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            plan = repo.get_study_plan(conn, int(target))
            return {"plan_id": int(target), "inputs_hash": plan["inputs_hash"] if plan else ""}
        finally:
            conn.close()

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
            if isinstance(intent, ExportStudyPlanIntent):
                return study_flow.describe_for_approval(conn, self.settings, int(target))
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

    # -- T2S: one email through the owner's Outlook --

    async def prepare_send_email(self, intent: IntentUnion, target: str | None,
                                 user_text: str) -> SendPreparation | str:
        return await asyncio.to_thread(self._prepare_send_sync, intent, target, user_text)

    def _day_start(self, now: datetime) -> datetime:
        return now.astimezone(self.settings.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    def _send_blocker(self, conn: sqlite3.Connection, now: datetime) -> str | None:
        """Checked when the card is made AND again when Send is clicked."""
        s = self.settings
        if not self.allow_network:
            return "Sending email is turned off in the public sandbox."
        if s.email_send_mode == "off":
            return ("Sending email is off (EMAIL_SEND_MODE=off in .env). "
                    "Ask me to draft the email and you can send it yourself.")
        if not s.outlook_send_account.strip():
            return "Set OUTLOOK_SEND_ACCOUNT in .env to the Outlook address to send from."
        if repo.is_paused(conn):
            return "The agent is paused, so no email is sent. Send /resume first."
        if repo.count_sends_since(conn, self._day_start(now)) >= s.email_send_max_per_day:
            return f"You have reached today's limit of {s.email_send_max_per_day} emails. Nothing was sent."
        return None

    def _owner_recipients(self, conn: sqlite3.Connection,
                          user_text: str) -> tuple[list[str], list[str], dict[str, str]]:
        """Recipients from the owner only: addresses typed in his own message, or contacts he
        saved whose name he wrote. Addresses inside stored mail, LMS pages or PDFs, the model's
        output and the source mail's sender are never used. After "cc" they go to Cc."""
        cc_m = re.search(r"\bcc\b", user_text, re.IGNORECASE)
        cc_pos = cc_m.start() if cc_m else None
        to: list[str] = []
        cc: list[str] = []
        sources: dict[str, str] = {}

        def add(addr: str, pos: int, src: str) -> None:
            if addr in sources:
                return
            sources[addr] = src
            (cc if cc_pos is not None and pos > cc_pos else to).append(addr)

        for m in EMAIL_RE.finditer(user_text):
            add(m.group(0).lower(), m.start(), "typed")
        for c in repo.list_contacts(conn):
            name = str(c["name"]).strip()
            if len(name) < 2:
                continue
            m = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", user_text, re.IGNORECASE)
            if m:
                add(str(c["address"]).lower(), m.start(), "contact")
        return to, cc, sources

    def _prepare_send_sync(self, intent: IntentUnion, target: str | None, user_text: str) -> SendPreparation | str:
        if not isinstance(intent, SendEmailIntent):
            return "That is not an email request."
        if detect_injection(user_text):
            return _INJECTION_REPLY
        now = self._now()
        conn = connect(self.db_path)
        try:
            if (blocked := self._send_blocker(conn, now)) is not None:
                return blocked
            if not target or not str(target).isdigit():
                return ("Which item is the email about? Give its #number, or its course code and title, "
                        "e.g. \"email chan@polyu.edu.hk about #12: can I submit on Friday?\"")
            row = repo.item_with_source(conn, int(target))
            if not row or row["status"] != "active":
                return f"No open item #{target}."
            if row["suspicious"]:
                return f"#{target} is flagged suspicious, so no email can come from it. Do not reply to that message."

            to, cc, sources = self._owner_recipients(conn, user_text)
            if not to:
                hint = ""
                if row["kind"] == "outlook":
                    sender = str(row["source_name"]).split(":", 1)[-1]
                    hint = (f" The notice came from {sender}; I never use an address from a mail unless you "
                            "type it yourself or save it as a contact.")
                return ("Who should get it? Type their address in your message, or save a contact first: "
                        "\"save contact name@polyu.edu.hk as Dr Chan\"." + hint)
            if len(to) + len(cc) > MAX_RECIPIENTS:
                return f"At most {MAX_RECIPIENTS} recipients (To and Cc) per email."

            contacts = {str(c["address"]).lower(): str(c["name"]) for c in repo.list_contacts(conn)}
            course = _one_line(row["course"] or "", 24)
            title = _one_line(row["title"], 120)
            due = ""
            if row["due_at"]:
                local = datetime.fromisoformat(row["due_at"]).astimezone(self.settings.tz)
                due = f" (listed as due {local:%a %d %b %H:%M})" if row["time_known"] else f" (listed as due {local:%a %d %b})"
            greeting = contacts.get(to[0], "Sir/Madam") if len(to) == 1 else "Sir/Madam"
            name = (repo.get_profile(conn).get("name") or "").strip()
            body = (f"Dear {greeting},\n\n"
                    f"I have a question about {('[' + course + '] ') if course else ''}{title}{due}.\n\n"
                    f"{_owner_question(user_text, intent.question)}\n\n"
                    f"Thank you.\n\nBest regards," + (f"\n{name}" if name else ""))
            subject = f"{('[' + course + '] ') if course else ''}Question about {title}"[:200]
            try:
                email = OutgoingEmail(from_account=self.settings.outlook_send_account.strip().lower(),
                                      to=tuple(to), cc=tuple(cc), subject=subject, body=body).validate()
            except EmailValidationError as exc:
                return f"I can't stage that email: {exc}."

            fields = email.as_signed_fields()
            mode = self.settings.email_send_mode
            verb = "Send this email" if mode == "send" else "Save this email to your Outlook Drafts (not sent)"
            diff_summary = (f"{verb} from Outlook ({email.from_account}):\n"
                            f"To: {', '.join(email.to)}\n"
                            + (f"Cc: {', '.join(email.cc)}\n" if email.cc else "")
                            + f"Subject: {email.subject}\n\n{email.body}")
            return SendPreparation(
                arguments={"email": fields, "item_id": str(target), "recipient_sources": sources, "mode": mode},
                email=fields,
                diff_summary=diff_summary,
            )
        finally:
            conn.close()

    def _execute_send(self, conn: sqlite3.Connection, tid: int, arguments: dict[str, Any],
                      now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval of exactly these fields. Every rule is
        checked again here: settings, pause, limit or contacts may have changed since the card."""
        def refuse(msg: str) -> dict[str, Any]:
            return {"ok": False, "sent": False, "item_id": tid, "message": msg}

        if (blocked := self._send_blocker(conn, now)) is not None:
            return refuse(blocked)
        if arguments.get("mode") != self.settings.email_send_mode:
            return refuse("The send setting changed after you approved. Nothing was sent; ask me again.")
        if str(arguments.get("item_id")) != str(tid):
            return refuse("Approval does not match the item. Nothing was sent.")
        try:
            email = OutgoingEmail.from_signed_fields(dict(arguments.get("email") or {}))
        except EmailValidationError as exc:
            return refuse(f"Not sent: {exc}.")
        if email.from_account != self.settings.outlook_send_account.strip().lower():
            return refuse("The From account changed after you approved. Nothing was sent.")
        row = repo.item_with_source(conn, tid)
        if not row or row["status"] != "active" or row["suspicious"]:
            return refuse(f"#{tid} is no longer an open, trusted item. Nothing was sent.")
        sources = dict(arguments.get("recipient_sources") or {})
        for addr in list(email.to) + list(email.cc):
            src = sources.get(addr)
            if src not in ("typed", "contact") or not is_plain_address(addr):
                return refuse("A recipient did not come from you. Nothing was sent.")
            if src == "contact" and repo.get_contact(conn, addr) is None:
                return refuse(f"{addr} is no longer a saved contact. Nothing was sent.")

        mode = self.settings.email_send_mode
        token_id = str(arguments.get("approval_token_id") or "")
        action_id = repo.create_action(conn, kind="send_email", payload={
            "item_id": tid, "from": email.from_account, "to": list(email.to), "cc": list(email.cc),
            "subject": email.subject, "body_sha256": email.body_sha256, "body_chars": len(email.body),
            "mode": mode, "approval_token_id": token_id, "recipient_sources": sources,
        }, proposed_at=now)
        outcome = deliver(email, mode=mode, client=self.mail_client())  # type: ignore[arg-type]
        result = outcome.status + (f" ({outcome.error_type})" if outcome.error_type else "")
        repo.decide_action(conn, action_id, "approved", decided_at=now, result=result)
        repo.append_audit_chain(conn, run_id=token_id or f"action-{action_id}", node_name="send_email",
                                tier="T2S", status="ok" if outcome.status != "failed" else "error",
                                error_type=outcome.error_type, now=now)
        at = now.astimezone(self.settings.tz).strftime("%H:%M")
        if outcome.status == "sent":
            msg = f"Sent {at} from Outlook ({email.from_account})."
        elif outcome.status == "saved_to_drafts" and outcome.error_type:
            msg = (f"Not sent: Outlook reported {outcome.error_type}. The email was saved in your Outlook "
                   "Drafts; send it from there.")
        elif outcome.status == "saved_to_drafts":
            msg = f"Saved {at} to your Outlook Drafts (not sent). Send it from Outlook."
        else:
            msg = f"Not sent: Outlook reported {outcome.error_type}. Nothing was saved."
        return {"ok": outcome.status != "failed", "sent": outcome.status == "sent",
                "saved_to_drafts": outcome.status == "saved_to_drafts", "sent_at": now.isoformat(timespec="seconds"),
                "account": "Outlook", "from": email.from_account, "action_id": action_id, "item_id": tid,
                "message": msg}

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
                payload: dict[str, Any] = {"query": intent_obj.query, "hits": hits}
                summary = f"Found {len(hits)} stored match(es) for '{intent_obj.query}'."
                if "notes" in intent_obj.sources:
                    notes = self._note_hits(conn, intent_obj.query)
                    if notes is not None:
                        payload["notes"] = notes
                        summary += f" {len(notes)} match(es) in your notes."
                return IntentExecutionResult(
                    summary_text=summary,
                    card_tool_name="render_search_card",
                    card_payload=payload,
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
                plan_id = study_flow.propose(conn, self.settings, now=now, days=intent_obj.horizon_days)
                view = study_flow.plan_view(conn, self.settings, plan_id)
                text = study_flow.plan_text(view)
                n = sum(1 for b in view["blocks"] if b["status"] == "planned")
                short = [i for i in view["items"] if i["shortfall_hours"] > 0]
                if not view["items"]:
                    summary = f"Nothing is due in the next {view['horizon_days']} days, so there is nothing to plan."
                else:
                    summary = (f"Planned {n} study block(s), {view['total_hours']:g} h over the next "
                               f"{view['horizon_days']} days.")
                    if short:
                        summary += f" {len(short)} item(s) don't fully fit; see the card."
                    if n:
                        summary += " Tap Add to calendar when it looks right."
                return IntentExecutionResult(
                    summary_text=summary,
                    card_tool_name="render_plan_card",
                    card_payload={**view, "markdown": text},
                )

            if isinstance(intent_obj, SetEffortIntent):
                iid = resolve_item_id(conn, intent_obj.item_id, intent_obj.title_hint)
                if iid is None:
                    msg = "Which item? Give its course code and title, or its #number."
                else:
                    repo.set_item_effort(conn, iid, intent_obj.hours)
                    repo.mark_study_plan_stale(conn, now=now, item_id=iid)
                    row = repo.item_with_source(conn, iid)
                    label = (f"[{row['course']}] " if row and row["course"] else "") + (row["title"] if row else f"#{iid}")
                    msg = (f"Noted: {label} needs about {intent_obj.hours:g} h of study. "
                           "Say \"plan my week\" to fit it in.")
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload={"action": "set_effort", "message": msg})

            if isinstance(intent_obj, UpdateStudyPrefsIntent):
                try:
                    prefs = update_study_prefs(
                        conn, window_start=intent_obj.window_start, window_end=intent_obj.window_end,
                        days=intent_obj.days, max_hours_per_day=intent_obj.max_hours_per_day,
                        prefer=intent_obj.prefer)
                    repo.mark_study_plan_stale(conn, now=now)
                    msg = f"Study settings saved. {describe_study_prefs(prefs)}"
                except ValueError as exc:
                    msg = f"Not changed: {exc}."
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload={"action": "update_study_prefs", "message": msg})

            if isinstance(intent_obj, StudyBlockStatusIntent):
                msg = self._block_status(conn, intent_obj, now)
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload={"action": "study_block", "message": msg})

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

            if isinstance(intent_obj, SaveContactIntent):
                if not is_plain_address(intent_obj.address):
                    msg = "That is not a plain email address, so I did not save it."
                else:
                    repo.save_contact(conn, intent_obj.address, intent_obj.name, now=now)
                    msg = (f"Saved contact {intent_obj.name} <{intent_obj.address}>. You can now say "
                           f"\"email {intent_obj.name} about #12: your question\".")
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload={"action": "save_contact", "message": msg})

            if isinstance(intent_obj, GeneralHelpIntent):
                return IntentExecutionResult(
                    summary_text=intent_obj.clarification_prompt,
                    card_tool_name="render_help_card",
                    card_payload={"message": intent_obj.clarification_prompt,
                                  "suggestions": list(intent_obj.suggestions)},
                )
            raise TypeError(f"{type(intent_obj).__name__} is not a T0/T1 intent")
        finally:
            conn.close()

    def _note_hits(self, conn: sqlite3.Connection, query: str) -> list[dict[str, str]] | None:
        """Notes matches as plain data (title, file name, snippet), or None when notes are not set up.

        Only the file name is returned, never a path. Nothing here goes to a model."""
        if self.settings.notes_dir is None:
            return None
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'note_meta'").fetchone()
        if not has or not conn.execute("SELECT 1 FROM note_meta LIMIT 1").fetchone():
            return None
        from secretary.collectors.notes_cortex import search_notes
        return [{"title": h.title, "name": Path(h.path).name, "snippet": h.snippet}
                for h in search_notes(conn, query, limit=5)]

    def _block_status(self, conn: sqlite3.Connection, intent: StudyBlockStatusIntent, now: datetime) -> str:
        """Tick off one block: the #number given, else today's open block (for the course, if named)."""
        if intent.block_id is not None:
            block_id = intent.block_id
        else:
            open_today = [b for b in study_flow.today_blocks(conn, self.settings, now=now)
                          if b["status"] in ("planned", "stale")
                          and (not intent.course_code
                               or re.sub(r"\s+", "", b["course"] or "").upper() == intent.course_code)]
            if not open_today:
                return "No open study block today" + (f" for {intent.course_code}" if intent.course_code else "") + "."
            started = [b for b in open_today if b["start"] <= now]
            block_id = (started[-1] if started else open_today[0])["id"]
        row = repo.get_study_block(conn, block_id)
        if row is None:
            return f"No study block #{block_id}."
        if not repo.set_study_block_status(conn, block_id, intent.status, now=now):
            return f"Study block #{block_id} is already {row['status']}."
        label = (f"[{row['course']}] " if row["course"] else "") + row["title"]
        if intent.status == "done":
            return f"Nice. Block #{block_id} ({label}) is done."
        return f"Skipped block #{block_id} ({label}). Say \"plan my week\" to fit the time back in."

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

            if action_type == "send_email":
                return self._execute_send(conn, tid, arguments, now)

            if action_type == "export_study_plan":
                if arguments.get("plan_id") != tid:
                    return {"ok": False, "message": "The approval does not match this plan."}
                try:
                    filename, ics = study_flow.approve(
                        conn, self.settings, plan_id=tid, signed_hash=str(arguments.get("inputs_hash") or ""),
                        now=now, approval_token_id=str(arguments.get("approval_token_id") or ""))
                except study_flow.StudyPlanError as exc:
                    return {"ok": False, "message": str(exc)}
                return {"ok": True, "plan_id": tid, "filename": filename,
                        "message": "Open the file to add the study blocks to your calendar. "
                                   "Importing it again later updates the same events.",
                        "ics_base64": base64.b64encode(ics).decode("ascii")}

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
