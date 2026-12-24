"""Natural-language router and service executor bridging AG-UI to secretary's local stores.

- The LLM gets a flat, $defs-free `FlatIntentCall` schema (grammar-safe on llama.cpp);
  the result is validated into the strict `IntentEnvelope` in Python.
- With no model (zero-GPU judge sandbox, offline tests) a deterministic bilingual keyword router runs.
- T2 targets are resolved to one exact stored id BEFORE the approval token is signed, and the
  approved action runs on that signed id only (never re-resolved from a fuzzy hint).
"""
from __future__ import annotations

import asyncio
import json
import base64
import hashlib
import math
import os
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace as dc_replace
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from secretary import (corrections, explain, lessons, logs_view, mydata, recipe_admin, requestlog, settings_edit,
                       site_admin, timeline, undo)
from secretary.chat.admin_intents import (
    TAB_PRESET,
    ADMIN_CARD_INTENTS,
    ADMIN_CHANGE_INTENTS,
    MODEL_CHANGE_REFUSAL,
    capabilities_text,
    detect_admin_change,
    detect_admin_request,
)
from secretary.collectors.cdp import CDPConnectionError, connect_cdp
from secretary.collectors.portal import teach as portal_teach
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface, execute_approved_action
from secretary.collectors.portal.links import danger_words_from
from secretary.collectors.sites import SiteError
from secretary.bot import commands, messages
from secretary.chat.agui_stream import IntentExecutionResult, SendPreparation
from secretary.safety import outbound_preview
from secretary.chat import profile_edit
from secretary.chat.smalltalk import chat_reply, greeting_reply
from secretary.chat.study_commands import detect_study_command
from secretary.chat.suggest import did_you_mean, suggest_prompts
from secretary.chat.intents import (
    AddReminderIntent,
    MailAccuracyIntent,
    WatchListIntent,
    WatchSiteIntent,
    detect_watch_list,
    detect_watch_request,
    detect_mail_accuracy_request,
    detect_reminder_request,
    ArchiveMailIntent,
    detect_archive_request,
    AgentStatusIntent,
    AskNotesIntent,
    ComplianceReportIntent,
    CheckMessageIntent,
    ExportCalendarIntent,
    ExportStudyPlanIntent,
    FinanceSummaryIntent,
    ForgetDataIntent,
    GeneralHelpIntent,
    AddSiteIntent,
    AddTypedSiteIntent,
    ChangeSettingIntent,
    DeleteRecipeIntent,
    EditSiteIntent,
    ListSitesIntent,
    RemoveSiteIntent,
    ReplayRecipeIntent,
    OpenSitesIntent,
    RunPortalGoalIntent,
    ShowBrowserStepIntent,
    SignInHandbackIntent,
    SettingsGuideIntent,
    SaveRecipeIntent,
    ShowGradesIntent,
    ShowLogsIntent,
    ShowRecipeIntent,
    ShowSettingsIntent,
    TeachSiteIntent,
    ToggleSiteIntent,
    IntentEnvelope,
    IntentUnion,
    ListOpportunitiesIntent,
    MarkDoneIntent,
    MarkInterestedIntent,
    PauseAgentIntent,
    SetDiscordDetailIntent,
    PlanStudyIntent,
    ProfileEdit,
    ProhibitedT3Intent,
    ReadDeadlinesIntent,
    ResolveConflictIntent,
    SaveContactIntent,
    SavePersonalDetailIntent,
    ScoutOpportunityIntent,
    SearchMemoryIntent,
    SendEmailIntent,
    SetEffortIntent,
    ExplainDecisionIntent,
    CorrectionIntent,
    ForgetLessonIntent,
    ShowLessonsIntent,
    ShowAuditIntent,
    ShowDigestIntent,
    ShowOpportunityIntent,
    ShowProfileIntent,
    ShowSkippedIntent,
    ShowTimelineIntent,
    UndoLastIntent,
    SnoozeItemIntent,
    StudyBlockStatusIntent,
    StageDraftIntent,
    UpdatePreferencesIntent,
    UpdateProfileIntent,
    UpdateStudyPrefsIntent,
    build_intent_router_system_prompt,
    detect_ask_notes,
    detect_check_message_request,
    detect_correction,
    detect_lesson_request,
    detect_discord_detail,
    detect_explain_request,
    detect_setup_request,
    detect_forget_request,
    detect_personal_detail_statement,
    detect_browser_step_request,
    detect_signin_handback,
    detect_settings_guide,
    detect_portal_goal,
    detect_resolve_conflict,
    detect_save_contact,
    detect_send_request,
    detect_timeline_request,
    detect_undo_request,
    normalize_day_string,
    valid_window_days,
    zh_day_string,
)
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.llm.client import JsonLLM
from secretary.pipeline.send_mail import (
    EMAIL_RE,
    MAX_RECIPIENTS,
    AutoOutlookClient,
    EmailValidationError,
    MailClient,
    OutgoingEmail,
    OutlookComClient,
    deliver,
    is_plain_address,
)
from secretary.collectors import notes_cortex
from secretary.pipeline import deadlines, form_fill, notes_answer, study_flow
from secretary.pipeline import mail_warn
from secretary.pipeline.collect import MAIL_KINDS, MUTE_AFTER
from secretary.pipeline.opportunities import rescore_all
from secretary.prefs import describe_study_prefs, load_interests, update_study_prefs
from secretary.safety import outbound, personal_detail, phishing
from secretary.safety.allowlist import is_allowed_url, is_site_url_allowed, normalize_url, read_url
from secretary.safety.approval_token import ApprovalBroker
from secretary.safety.untrusted import detect_canary_leak, detect_injection, inject_canary
from secretary.store import finance_db, repo
from secretary.store.db import connect

_COURSE_RE = re.compile(r"\b([A-Z]{2,5}\s?\d{3,4}[A-Z]?)\b", re.IGNORECASE)
_NUM_ID_RE = re.compile(r"#(\d+)\b")
_ZH_RE = re.compile(r"[一-鿿]")
_T3_DEFAULT_ALTERNATIVES: dict[str, str] = {
    "credential_login": (
        "For security, I never type passwords or sign in for you (T3). "
        "Say \"let me sign in\" or \"open sign in for <site>\" and I will open the sign-in page "
        "in Agent Chrome so you can sign in yourself, then reply \"done\"."
    ),
    "bank_payment_or_transfer": (
        "Finance Vault is read-only — I never make payments or transfers (T3). "
        "I can export a bill reminder or draft a note for you instead."
    ),
    "portal_submission": (
        "Direct form or portal submission is disabled (T3). "
        "I can prepare a checklist or calendar reminder instead."
    ),
    "delete_external_data": (
        "Deleting external emails or portal data is disabled (T3)."
    ),
}
_LOGIN_WORD_RE = re.compile(r"\b(?:sign[\s-]?in|log[\s-]?in|login|password)\b|登入|密碼", re.IGNORECASE)
_DIGEST_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DRAFT_PLACEHOLDER = "[Write your question here]"
_INJECTION_REPLY = (
    "That message contains instructions aimed at the assistant itself (a prompt-injection pattern), "
    "so I did not act on it. If you pasted an email, I will treat it as data: ask me a question about it."
)

_SETUP_HELP = {
    "en": ("Open Settings and press 'Open the setup guide'. It sets up the AI with one download, opens your school's "
           "sign-in pages (you sign in yourself), then does a first check. You can skip any step."),
    "zh-HK": ("去 Settings 撳「Open the setup guide」。佢會一次過下載好 AI、打開你學校嘅登入頁（由你自己登入），"
              "然後做第一次檢查。每一步都可以跳過。")}
_NO_AI_YET = {
    "en": ("The AI is not set up on this PC yet, so I only understand simple requests such as 'What's due this week?'. "
           "Open Settings and press 'Open the setup guide' to add it."),
    "zh-HK": "呢部電腦未設定 AI，所以我暫時只明簡單問題，例如「今個禮拜有咩要交？」。去 Settings 撳「Open the setup guide」就可以加返。"}
_ID_LOOKS_LIKE = "That looks like an ID number. Say 'my HKID is …' to save it, or remove it."
_VAULT_CLOSED = "I could not open the private vault on this PC, so nothing was saved."
_DETAILS_CHANGED = "Your details changed since the card; upload it again."

_IntentName = Literal[
    "read_deadlines", "search_memory", "list_opportunities", "plan_study", "finance_summary",
    "compliance_report", "general_help", "mark_done", "snooze_item", "update_preferences",
    "export_calendar", "stage_draft", "scout_opportunity", "send_email", "prohibited_t3",
    "pause_agent", "agent_status", "show_digest", "show_opportunity", "mark_interested",
    "show_profile", "show_skipped", "show_audit", "update_profile", "resolve_conflict", "show_timeline",
    "check_message", "ask_notes", "explain_decision", "show_settings", "show_logs", "show_grades", "list_sites",
    "sign_in_handback",
]


class FlatIntentCall(BaseModel):
    """Grammar-safe flat schema (no $defs / oneOf) for llama.cpp decoders."""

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
    keep_item_id: str | None = None
    keep_source: Literal["email", "lms", "timetable"] | None = None
    hours: int = Field(default=24, ge=1, le=336)
    add_keep: list[str] = Field(default_factory=list)
    add_skip: list[str] = Field(default_factory=list)
    remove_terms: list[str] = Field(default_factory=list)
    digest_time: str | None = None
    # unconstrained here on purpose (99 must not fail the whole reply); `to_envelope` turns bad values into None
    digest_days: str | None = None
    routine_window_days: int | None = None
    opps_days: str | None = None
    paused: bool = True
    digest_kind: Literal["daily", "weekly"] = "daily"
    profile_kind: Literal["profile", "portfolio"] = "profile"
    timeline_days: int | None = None  # out of range = the default, never an error
    profile_field: str | None = None
    profile_value: str | None = None
    profile_add: bool = False
    question: str | None = None
    explain_aspect: Literal["skipped", "type", "urgent", "opportunity", "warning", "suspicious"] | None = None
    tone: Literal["polite", "concise", "formal"] = "polite"
    finance_focus: Literal["overview", "bills_due", "duplicates", "phishing_quarantine"] = "overview"
    setting_name: str | None = None  # show_settings: the setting the owner named (reads only)
    log_scope: Literal["errors", "audit", "privacy", "site_run", "dead_letters", "requests"] = "errors"
    site_name: str | None = None
    signin_action: Literal["open", "done", "cancel"] = "open"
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
                # invalid values are "no change", exactly like digest_time
                digest_days=normalize_day_string(self.digest_days),
                window_days=valid_window_days(self.routine_window_days),
                opps_days=normalize_day_string(self.opps_days),
            )
        elif self.intent == "update_profile":
            parsed = UpdateProfileIntent(field=self.profile_field or "", value=self.profile_value or "",
                                         add=self.profile_add)
        elif self.intent == "pause_agent":
            parsed = PauseAgentIntent(paused=self.paused)
        elif self.intent == "agent_status":
            parsed = AgentStatusIntent()
        elif self.intent == "show_digest":
            parsed = ShowDigestIntent(kind=self.digest_kind)
        elif self.intent == "show_opportunity":
            parsed = ShowOpportunityIntent(opp_id=self.opp_id, title_hint=hint)
        elif self.intent == "mark_interested":
            parsed = MarkInterestedIntent(opp_id=self.opp_id, title_hint=hint)
        elif self.intent == "show_profile":
            parsed = ShowProfileIntent(kind=self.profile_kind)
        elif self.intent == "show_skipped":
            parsed = ShowSkippedIntent()
        elif self.intent == "show_audit":
            parsed = ShowAuditIntent(item_id=self.item_id, title_hint=hint)
        elif self.intent == "show_timeline":
            parsed = ShowTimelineIntent(days=self.timeline_days if (
                isinstance(self.timeline_days, int) and 1 <= self.timeline_days <= 90) else 1)
        elif self.intent == "explain_decision":  # read-only: fixed sentences from stored facts, no state change
            parsed = ExplainDecisionIntent(item_id=self.item_id, title_hint=hint, aspect=self.explain_aspect,
                                           reply_language=self.reply_language)
        elif self.intent == "check_message":
            # no text field on purpose: a pasted message is read by code before routing, never by the model
            parsed = CheckMessageIntent(item_id=self.item_id, reply_language=self.reply_language)
        elif self.intent == "ask_notes":
            parsed = AskNotesIntent(question=(self.question or self.query or raw_text)[:400])
        elif self.intent == "resolve_conflict":
            parsed = ResolveConflictIntent(item_id=self.item_id, keep_item_id=self.keep_item_id,
                                           keep_source=self.keep_source, title_hint=hint)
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
            action = self.attempted_t3_action
            alt = _T3_DEFAULT_ALTERNATIVES.get(action, _T3_DEFAULT_ALTERNATIVES["portal_submission"])
            parsed = ProhibitedT3Intent(attempted_action=action, safe_t2_alternative=alt)
        elif self.intent == "show_settings":
            parsed = ShowSettingsIntent(name=(self.setting_name or None) and self.setting_name[:60])
        elif self.intent == "show_logs":
            parsed = ShowLogsIntent(scope=self.log_scope, site=(self.site_name or None) and self.site_name[:60])
        elif self.intent == "show_grades":
            parsed = ShowGradesIntent(course=self.course_code)
        elif self.intent == "list_sites":
            parsed = ListSitesIntent()
        elif self.intent == "sign_in_handback":
            parsed = SignInHandbackIntent(
                action=self.signin_action,
                site=(self.site_name or None) and self.site_name[:80],
                reply_language=self.reply_language,
            )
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


# --- settings / read-only phrases for the keyword router (EN + 中文) ----------------------------------

_EN_DAY = (r"(?:mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|"
           r"sat(?:urday)?|sun(?:day)?)")
_EN_DAY_RANGE = re.compile(rf"\b({_EN_DAY})s?\s*(?:-|to|through|until)\s*({_EN_DAY})s?\b")
_EN_DAY_WORD = re.compile(rf"\b({_EN_DAY})s?\b")
_WINDOW_RES = (
    re.compile(r"\blook(?:ing)?\s+ahead\s+(?:for\s+|by\s+|to\s+)?(\d{1,3})\s*days?\b"),
    re.compile(r"\b(\d{1,3})\s*days?\s+(?:ahead|in\s+advance)\b"),
    re.compile(r"\bwindow\s+(?:of\s+|to\s+)?(\d{1,3})\b"),
    re.compile(r"(?:睇多|望多|提前|預覽|預先睇)\s*(\d{1,3})\s*[日天]"),
)
_TIME_RES = (
    re.compile(r"(?<![\d:.])([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)"),
    re.compile(r"\b(1[0-2]|0?[1-9])\s*(am|pm)\b"),
)
_CHANGE_EN = ("only", "every", "each", "change", "set", "switch", "make", "send", "move", "update",
              "instead", "from now")
_CHANGE_ZH = ("改", "轉", "換", "變", "只", "設", "做", "收", "發", "送")
_AGENTISH = ("agent", "alerts", "alert", "notifications", "collector", "collectors", "secretary", "bot",
             "提醒", "通知", "收集", "代理")
_COMPLIANCE_WORDS = ("pcpd", "pdpo", "compliance", "privacy", "data protection", "data-protection",
                     "合規", "私隱", "資料保障")


def _en_days(low: str) -> str | None:
    if re.search(r"\bweekdays?\b|\bwork\s*days?\b|\bworking\s+days?\b", low):
        return "mon-fri"
    if re.search(r"\bweekends?\b", low):
        return "sat-sun"
    if m := _EN_DAY_RANGE.search(low):
        return f"{m.group(1)[:3]}-{m.group(2)[:3]}"
    names = list(dict.fromkeys(m.group(1)[:3] for m in _EN_DAY_WORD.finditer(low)))
    if names:
        return ",".join(names)
    if re.search(r"\b(?:daily|every\s*day|everyday|each\s+day)\b", low):
        return "daily"
    return None


def _clock_from(low: str) -> str | None:
    if m := _TIME_RES[0].search(low):
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if m := _TIME_RES[1].search(low):
        hour = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" else 0)
        return f"{hour:02d}:00"
    return None


def _routine_change(text: str, low: str) -> UpdatePreferencesIntent | None:
    """A /routine change spelled in words, or None. Values are checked like the model's: a bad
    one is None (no change). Needs a change word, so "show my daily digest" stays a read."""
    zh = bool(_ZH_RE.search(text))
    window = next((int(m.group(1)) for r in _WINDOW_RES if (m := r.search(low))), None)
    mentions_routine = _has(low, "digest", "routine", "摘要", "例行")
    changing = _has(low, *_CHANGE_EN, *_CHANGE_ZH)
    days = time_str = None
    if mentions_routine and changing:
        days = normalize_day_string(zh_day_string(text) if zh else None) or normalize_day_string(_en_days(low))
        if days == "daily" and zh and not _has(low, *_CHANGE_ZH[:-3]):
            days = None  # "每日摘要" is a name, not a request, unless a change word comes with it
        time_str = _clock_from(low)
    if window is None and days is None and time_str is None:
        return None
    opps = days if days and _has(low, "opportunities", "opportunity", "opps", "機會") else None
    return UpdatePreferencesIntent(digest_time=time_str, digest_days=None if opps else days,
                                   window_days=valid_window_days(window), opps_days=opps)


_PROV_EN = (
    re.compile(r"\bwhy\b.{0,80}\b(?:due|deadline|date|dated|on\s+(?:mon|tue|wed|thu|fri|sat|sun))", re.I),
    re.compile(r"\bwhere\b.{0,30}\b(?:get|got|find|found|come|came|see|saw|read|from)\b.{0,50}\b(?:date|deadline|due|that|this|it)\b", re.I),
    re.compile(r"\b(?:source|sources|provenance)\b.{0,40}\b(?:date|deadline|due)\b", re.I),
    re.compile(r"\bhow\s+do\s+you\s+know\b.{0,60}\b(?:due|date|deadline)\b", re.I),
    re.compile(r"\bwhich\s+(?:email|mail|source)\b.{0,40}\b(?:date|deadline|due|say|said)\b", re.I),
)
_PROV_ZH = re.compile(r"邊度(?:話|睇到|嚟|來|講|見到|搵到)|點解.{0,40}(?:交|死線|截止|限期|日期)|(?:日期|死線|限期).{0,6}(?:來源|出處)|(?:來源|出處)")
_PROV_BARE = re.compile(r"^\s*(?:why|why\s+that|why\s+is\s+that|點解|點解呀?)\s*[?？]?\s*$", re.I)


def _asks_provenance(text: str, low: str) -> bool:
    """'why is the ABCT lab due Friday?', 'where did you get that date?', '邊度話星期五交?': a question
    about where a deadline came from. Questions only; a statement never routes here."""
    return bool(_PROV_BARE.match(text) or _PROV_ZH.search(text) or any(rx.search(low) for rx in _PROV_EN))


def _settings_route(text: str, low: str, *, explicit_id: str | None, hint: str,
                    course: str | None) -> IntentUnion | None:
    """Keyword route for the settings and read-only phrases (pause, status, routine, digest, ...)."""
    if edits := profile_edit.keyword_edits(text):
        first, rest = edits[0], edits[1:]
        return UpdateProfileIntent(
            field=first.field, value=first.value, add=first.add,
            more=[ProfileEdit(field=e.field, value=e.value, add=e.add) for e in rest])
    words = len(low.split())
    agentish = _has(low, *_AGENTISH)
    if _has(low, "暫停", "暂停") or (_has(low, "pause") and (words <= 3 or agentish)):
        if not _has(low, "resume", "unpause", "恢復", "恢复", "繼續", "继续"):
            return PauseAgentIntent(paused=True)
    if (_has(low, "resume", "unpause") and (words <= 3 or agentish)) or (
            _has(low, "恢復", "恢复", "繼續", "继续") and (len(text) <= 10 or agentish)):
        return PauseAgentIntent(paused=False)
    if _has(low, "status", "狀態", "状态", "狀況") and (
            words <= 3 or _has(low, "agent", "you", "your", "system", "bot", "secretary", "running",
                               "你", "系統", "代理")):
        return AgentStatusIntent()
    if (change := _routine_change(text, low)) is not None:
        return change
    if _has(low, "routine", "例行"):
        return UpdatePreferencesIntent()  # nothing to change: shows the current routine
    if _has(low, "weekly", "每週", "每周", "週報", "周報", "周报") and (
            _has(low, "review", "digest", "summary", "recap", "週報", "周報", "周报", "回顧", "回顾")):
        return ShowDigestIntent(kind="weekly")
    if _has(low, "digest", "摘要"):
        return ShowDigestIntent(kind="daily")
    if _has(low, "portfolio", "作品集"):
        return ShowProfileIntent(kind="portfolio")
    if _has(low, "profile", "個人檔案", "個人資料") and not _has(
            low, "update", "change", "set", "edit", "改", "更新"):
        return ShowProfileIntent(kind="profile")
    if _has(low, "skipped", "what did you skip", "跳過", "被過濾", "過濾咗"):
        return ShowSkippedIntent()
    if _has(low, "audit", "查核", "審計") and not _has(low, *_COMPLIANCE_WORDS):
        if explicit_id:
            return ShowAuditIntent(item_id=explicit_id)
        if course:
            return ShowAuditIntent(title_hint=hint)
    if _asks_provenance(text, low):
        return ShowAuditIntent(item_id=explicit_id, title_hint=hint)  # "why is the lab due Friday?"
    opp_word = _has(low, "opportunity", "opp", "機會")
    if _has(low, "interested", "有興趣", "感興趣") and (
            opp_word or explicit_id or _has(low, "mark", "track", "標記")):
        return MarkInterestedIntent(opp_id=explicit_id, title_hint=hint)
    if opp_word and not _has(low, "scout", "clash", "撞期", "calendar", "ics", "draft", "email") and (explicit_id or _has(low, "detail", "details", "card", "more about", "tell me about",
                                         "詳情", "資料")):
        return ShowOpportunityIntent(opp_id=explicit_id, title_hint=hint)
    return None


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

    if (check := detect_check_message_request(text)) is not None:
        return env(check, 0.95)  # scanned by code only
    if (admin := detect_admin_request(text)) is not None:
        return env(admin, 0.95)  # settings, logs, grades, sites: the owner's own words
    if (forget := detect_forget_request(text)) is not None:
        return env(forget, 0.95)  # always ends in an Approve card (or a pointer to Settings), never a delete
    if (timeline_req := detect_timeline_request(text)) is not None:
        return env(timeline_req, 0.9)
    if (signin_req := detect_signin_handback(text)) is not None and not signin_req.bare:
        return env(signin_req, 0.95)
    if (ask_notes := detect_ask_notes(text, loose=True)) is not None:
        return env(ask_notes, 0.9)  # a question about the owner's own notes
    if _has(low, "audit", "查核", "審計") and explicit_id and not _has(low, *_COMPLIANCE_WORDS):
        return env(ShowAuditIntent(item_id=explicit_id), 0.9)  # "audit #12" is one item, not the report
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
    if (settings_intent := _settings_route(text, low, explicit_id=explicit_id, hint=hint, course=course)) is not None:
        return env(settings_intent, 0.9)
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
show view details detail card interested track status
why where did get got source sources come came from which one say says said use keep trust go with take
date dates email mail blackboard canvas moodle lms timetable page know that
""".split())


# Cantonese filler that says nothing about WHICH item ("用電郵個日期": use the email date)
_ZH_FILLER = re.compile(r"電郵|郵件|信件|日期|日子|死線|限期|邊度|睇到|點解|點樣|星期[一二三四五六日天]|[用揀跟信個嘅嗰話係交咩呢呀啊]")


def _hint_tokens(hint: str, course: str | None) -> list[str]:
    hint = _ZH_FILLER.sub(" ", hint)
    toks = re.findall(r"[a-z0-9]+|[一-鿿]{2,}", hint.lower())
    course_low = (course or "").lower()
    return [t for t in toks if t not in _HINT_STOPWORDS and len(t) >= 3 and t != course_low
            and not (course_low and t in course_low)]


def _rid(r: Any) -> int:
    return int(r["id"] if isinstance(r, sqlite3.Row) else r.id)


def _pick_best(rows: list[Any], tokens: list[str], hay) -> list[Any]:
    """Every row tied for best match, or [] when the best one covers less than half the content tokens."""
    if not tokens:
        return list(rows) if len(rows) == 1 else []
    scored = [(sum(1 for t in tokens if t in hay(r)), r) for r in rows]
    best = max((s for s, _ in scored), default=0)
    if best < max(1, math.ceil(len(tokens) / 2)):
        return []
    return [r for s, r in scored if s == best]


def _pick_unique(rows: list[Any], tokens: list[str], hay) -> int | None:
    """Best match must cover at least half the content tokens and be the only one at that score."""
    winners = _pick_best(rows, tokens, hay)
    return _rid(winners[0]) if len(winners) == 1 else None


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


def resolve_conflict_group(conn: sqlite3.Connection, item_id: str | None, title_hint: str | None) -> list[int]:
    """The active deadline(s) a "why" / "use the email date" message is about.

    A task whose sources disagree has two active items with the same title, so a plain title hint is
    ambiguous. Here a tie is accepted only when every tied item is the same task (`same_task`); two
    different tasks still give []. With no hint at all, the one task that has a conflict, if there is
    exactly one."""
    if item_id and str(item_id).strip().lstrip("#").isdigit():
        iid = int(str(item_id).strip().lstrip("#"))
        return [iid] if conn.execute("SELECT 1 FROM item WHERE id=? AND suspicious=0", (iid,)).fetchone() else []
    rows = conn.execute(
        "SELECT id, title, course, evidence_quote FROM item WHERE status='active' AND suspicious=0 "
        "AND type='deadline' ORDER BY due_at IS NULL, due_at, id LIMIT 300").fetchall()
    course_m = _COURSE_RE.search(title_hint or "")
    course = re.sub(r"\s+", "", course_m.group(1)).upper() if course_m else None
    if course:
        rows = [r for r in rows if re.sub(r"\s+", "", (r["course"] or "")).upper() == course]
    tokens = _hint_tokens(title_hint or "", course)
    if rows and (tokens or course):
        winners = _pick_best(rows, tokens, lambda r: f"{r['course'] or ''} {r['title']}".lower())
        if winners and all(deadlines.same_task(winners[0]["title"], winners[0]["course"], w["title"], w["course"])
                           for w in winners[1:]):
            return [int(w["id"]) for w in winners]
        return []
    groups = {frozenset({int(r["id"]), *(c.other_item_id for c in deadlines.find_conflicts(conn, int(r["id"])))})
              for r in rows}
    groups = {g for g in groups if len(g) > 1}
    return sorted(next(iter(groups))) if len(groups) == 1 else []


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

def _number(text: str, *, minutes_ok: bool = False) -> int:
    m = re.fullmatch(r"\s*(\d{1,4})\s*(s|sec|secs|seconds?|m|min|mins|minutes?|requests?|pages?)?\s*[.!]?\s*", text, re.I)
    if not m:
        raise SiteError("Give a whole number.")
    n = int(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit.startswith("m") and minutes_ok:
        n *= 60
    return n


def _site_changes(site: Any, intent: EditSiteIntent) -> dict[str, Any]:
    """One chat edit as the fields `site_admin.plan_edit` takes (validated there)."""
    value = intent.value.strip()
    if intent.field == "page_budget":
        return {"page_budget": _number(value)}
    if intent.field == "time_limit_s":
        return {"time_limit_s": _number(value, minutes_ok=True)}
    if intent.field in ("name", "start_url"):
        return {intent.field: value}
    if intent.field == "kind":
        return {"kind": value.lower()}
    field = "signin_hosts" if "signin" in intent.field else "allowed_hosts"
    current = list(getattr(site, field))
    host = value.lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if intent.field.startswith("add"):
        return {field: [*current, host]}
    if host not in current:
        raise SiteError(f"{host} is not in that list. Nothing to remove.")
    if field == "allowed_hosts" and host == site.host:
        raise SiteError("That is the start page's host; change the start page instead.")
    return {field: [h for h in current if h != host]}


def _grades_text(conn: sqlite3.Connection, course: str | None) -> str:
    """Grades the Canvas reader stored, grouped by course. Text from the site is escaped."""
    esc = messages.esc
    rows = repo.list_grades(conn)
    if course:
        key = course.replace(" ", "").upper()
        rows = [r for r in rows if key in (r["course_name"] or "").replace(" ", "").upper()]
    if not rows:
        return ("No grades stored yet. They are read from your course sites on the next collect." if not course
                else f"No grades stored for {course}.")
    by_course: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_course.setdefault(r["course_name"], []).append(r)
    lines = ["Your grades (read from your course sites):"]
    shown = 0
    for name, items in by_course.items():
        total = next((r for r in items if not r["assignment_id"]), None)
        head = f"{esc(name)[:80]}"
        if total is not None:
            head += f": current total {_score(total)}"
        lines.append(head)
        for r in [r for r in items if r["assignment_id"]][:8]:
            lines.append(f"  - {esc(r['title'])[:80]}: {_score(r)}")
            shown += 1
        if shown > 40:
            lines.append("... more on the dashboard (Grades).")
            break
    return "\n".join(lines)


def _score(r: sqlite3.Row) -> str:
    parts = []
    if r["score"] is not None and r["points_possible"]:
        parts.append(f"{r['score']:g}/{r['points_possible']:g}")
    elif r["score"] is not None:
        parts.append(f"{r['score']:g}")
    if r["grade"]:
        parts.append(f"({messages.esc(str(r['grade']))[:20]})")
    return " ".join(parts) or "not graded yet"


_NOTE_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)


_COURSE_LINE_RE = re.compile(r"\b([A-Z]{2,5}\s?\d{3,4}[A-Z]?)\b[\s:\-–|]*([^\n|]{3,80})")
_GOAL_STOP = frozenset("""a an and the to my me i im i'm in on of for it its is are be with find suitable good course
courses subject subjects recommend suggest open polyu estudent cart add please can you could which what some one
interested into about look search show list get best""".split())
_RECOMMEND_RE = re.compile(r"\b(?:recommend|suggest|suitable|which\s+(?:course|subject)|find\s+(?:me\s+)?a)\b|推薦|建議",
                           re.IGNORECASE)


_PROFILE_WORDS_RE = re.compile(r"\b(?:profile|portfolio|cv|résumé|resume)\b|作品集|個人資料|檔案", re.IGNORECASE)
_OPP_WORDS_RE = re.compile(r"#\s?\d+|\b(?:opportunit\w*|competitions?|scholarships?|internships?|hackathons?|"
                           r"challenges?|programmes?|programs?|events?|award|grant|exchange|volunteer\w*)\b|機會|比賽|獎學金|實習|活動",
                           re.IGNORECASE)


_PREFS_WORDS_RE = re.compile(
    r"\b(?:digest|routine|keep|skip|interest|window|look\s+ahead|every\s*day|weekdays?|weekends?|"
    r"mon|tue|wed|thu|fri|sat|sun|\d{1,2}[:.]\d{2}|\d{1,2}\s*(?:am|pm))\b|摘要|例行|平日|週末|睇多",
    re.IGNORECASE,
)


# The activity log answers only "what did you do"; "are these the dates you saved?" is a different question.
_ACTIVITY_WORDS_RE = re.compile(r"\b(?:did|do|done|doing|chang\w+|work\w*|handled?|happen\w*|activity|timeline|history|logs?|"
                                r"recently|actions?|up\s+to|busy)\b|做|改|處理|紀錄|記錄|最近|時間線", re.IGNORECASE)


def _off_topic_route(parsed: Any, text: str) -> bool:
    """True when the model picked an unrelated card the owner's words do not name."""
    if isinstance(parsed, ShowTimelineIntent):
        return not _ACTIVITY_WORDS_RE.search(text or "")
    if isinstance(parsed, ShowProfileIntent):
        return not _PROFILE_WORDS_RE.search(text or "")
    if isinstance(parsed, (MarkInterestedIntent, ShowOpportunityIntent, ListOpportunitiesIntent)):
        return not _OPP_WORDS_RE.search(text or "")
    if isinstance(parsed, UpdatePreferencesIntent):
        has_change = bool(
            parsed.add_keep or parsed.add_skip or parsed.remove_terms
            or parsed.digest_time or parsed.digest_days or parsed.window_days or parsed.opps_days
        )
        return (not has_change) and (not _PREFS_WORDS_RE.search(text or ""))
    return False


def _page_end_summary(title: str, text: str, goal: str) -> dict[str, Any]:
    """The page a run ended on, read by code: its title and the subjects listed on it (code and name), the ones
    that share words with the goal first. Nothing here is pressed, and no model picks anything."""
    words = {w for w in re.findall(r"[a-z]{2,}", (goal or "").lower()) if w not in _GOAL_STOP}
    if "ai" in re.findall(r"\b[a-z]+\b", (goal or "").lower()):
        words |= {"artificial", "intelligence"}
    seen: dict[str, str] = {}
    for m in _COURSE_LINE_RE.finditer(text or ""):
        code = m.group(1).replace(" ", "")
        if code not in seen:
            seen[code] = " ".join(m.group(2).split())[:70]
    courses = []
    for code, name in seen.items():
        low = name.lower()
        score = sum(1 for w in words if re.search(rf"\b{re.escape(w)}", low))
        courses.append({"code": code, "name": name, "match": score})
    courses.sort(key=lambda c: -c["match"])
    return {"title": " ".join((title or "").split())[:80], "courses": courses[:8],
            "recommend": bool(_RECOMMEND_RE.search(goal or "")), "words": sorted(words)[:6]}


def _page_end_lines(end: dict[str, Any], *, zh: bool) -> list[str]:
    title = end.get("title") or ("呢頁" if zh else "this page")
    courses = end.get("courses") or []
    matched = [c for c in courses if c.get("match")]
    lines: list[str] = []
    if end.get("recommend") and matched:
        lines.append((f"喺「{title}」同你講嘅（{', '.join(end.get('words') or [])}）最夾嘅科目：" if zh else
                      f"On \"{title}\", these subjects match what you asked for ({', '.join(end.get('words') or [])}):"))
        lines += [f"- {c['code']} {c['name']}" for c in matched[:5]]
        lines.append("我只係用字眼配對，揀之前睇吓科目內容。加入購物車要你批准張卡。" if zh else
                     "I matched them by their names only, so check each subject's details before you choose. "
                     "Adding one to your cart waits for your OK on a card.")
    elif courses:
        lines.append((f"「{title}」列出嘅科目：" if zh else f"Subjects listed on \"{title}\":"))
        lines += [f"- {c['code']} {c['name']}" for c in courses[:6]]
        if end.get("recommend"):
            lines.append("冇一科個名同你講嘅字眼夾，所以我冇推薦。" if zh else
                         "None of their names match what you asked for, so I am not recommending one.")
    else:
        lines.append((f"我停喺「{title}」，嗰度冇科目清單。打開 Subject Search（選科搜尋）頁，再叫我喺嗰頁搵。" if zh else
                      f"I stopped on \"{title}\" and found no list of subjects there. Open the subject search page in "
                      "eStudent and ask me again on that page.") if end.get("recommend") else
                     (f"我停喺「{title}」。" if zh else f"I stopped on \"{title}\"."))
    return lines


# timetable-like columns, in the order a student reads a class: what, which session, when, where
_COL_ORDER = (
    ("code", re.compile(r"subject\s*code|course\s*code|\bcode\b|subject|course", re.I)),
    ("kind", re.compile(r"class|component|activity|type|session|group|section", re.I)),
    ("day", re.compile(r"\bday\b|weekday|date", re.I)),
    ("time", re.compile(r"time|start|end|period|hours?", re.I)),
    ("venue", re.compile(r"venue|room|location|place|classroom", re.I)),
    ("title", re.compile(r"title|name|description", re.I)),
)
_HEADER_WORD_RE = re.compile(r"^(?:subject(?:\s*code)?|course(?:\s*code)?|code|title|class|component|activity|type|"
                             r"session|group|section|day|date|time|start|end|venue|room|location|lecturer|teacher|"
                             r"instructor|week|remarks?)$", re.I)


def _table_preview(rows: list[Any]) -> list[str]:
    """Short lines for a read table, written by code: repeated header rows dropped, a subject code carried down to
    its later sessions, and the columns a student reads first (code, class, day, time, venue) kept."""
    out: list[str] = []
    dict_rows = [r for r in rows if isinstance(r, dict)]
    if not dict_rows:
        for row in rows:
            cells = [str(c)[:40] for c in list(row)[:5] if str(c).strip()]
            if cells:
                out.append(" | ".join(cells))
        return out
    keys: list[str] = []
    for r in dict_rows:  # every column any row has (a header row may name fewer)
        keys += [k for k in r if k not in keys]
    picked: list[str] = []
    time_key = None
    clock = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
    for name, rx in _COL_ORDER:
        cands = [k for k in keys if rx.search(str(k)) and k not in picked]
        if name == "time" and len(cands) > 1:
            # "Period" (a number) and "Time" (08:30-10:20) may both be there: take the one holding clock times
            cands.sort(key=lambda k: -sum(1 for r in dict_rows if clock.search(str(r.get(k, "")))))
        if cands:
            picked.append(cands[0])
            if name == "time":
                time_key = cands[0]
    if len(picked) < 2:
        picked = keys[:5]
    carry: dict[str, str] = {}
    for row in dict_rows:
        vals = [str(v).strip() for v in row.values() if str(v).strip()]
        if not vals:
            continue
        if sum(1 for v in vals if _HEADER_WORD_RE.match(v) or v in row) * 2 >= len(vals) \
                and not any(ch.isdigit() for v in vals for ch in v):
            continue  # a second header row, not a class
        cells = []
        for k in picked[:5]:
            v = " ".join(str(row.get(k, "")).split())[:40]
            if not v and k == picked[0] and carry.get(k):
                v = carry[k]  # a later session of the same subject: the page leaves its code blank
            if k == time_key and re.fullmatch(r"\d{1,2}", v):
                v = f"period {v}"  # the page gives a period number, not a clock time
            if v:
                carry[k] = v
                cells.append(v)
        if cells:
            line = " | ".join(cells)
            if not out or out[-1] != line:
                out.append(line)
    return out


def _portal_findings(extracted: dict[str, Any], *, zh: bool) -> str:
    """What the browser agent read, written by code from the page data (never the model's words)."""
    lines: list[str] = []
    if extracted.get("page_end"):
        return "\n".join(_page_end_lines(extracted["page_end"], zh=zh))
    gpa = extracted.get("gpa_credits") or {}
    if gpa:
        bits = []
        for key, en, hk in (("cgpa", "Cumulative GPA", "累積 GPA"), ("gpa", "GPA", "GPA"),
                            ("credits_earned", "Credits earned", "已修學分"),
                            ("credits_required", "Credits required", "所需學分")):
            if gpa.get(key) is not None:
                bits.append(f"{hk if zh else en}: {gpa[key]}")
        if bits:
            lines.append("- " + " | ".join(bits))
        grades = gpa.get("grades") or []
        if grades:
            lines.append(("- 成績：" if zh else "- Grades: ") + str(len(grades)) + (" 科" if zh else " subjects"))
    secs = extracted.get("course_sections") or []
    seen: list[tuple[str, str]] = []
    for sec in secs:
        key = (str(sec.get("course_code", "")), str(sec.get("section", "")))
        if key in seen:
            continue
        seen.append(key)
        if len(seen) > 12:
            lines.append("- ...")
            break
        lines.append(f"- {key[0]} {key[1]} {sec.get('day', '')} {sec.get('start_hhmm', '')}-{sec.get('end_hhmm', '')}"
                     f" {sec.get('venue', '')}".rstrip())
    rows = extracted.get("table_rows") or []
    if rows and not secs and not gpa:
        shown = _table_preview(rows)
        lines.append(f"- 讀到 {len(rows)} 行表格資料：" if zh else f"- Read {len(rows)} table rows:")
        lines += ["  " + ln for ln in shown[:10]]  # the page's own cells, shortened; the full table stays in the tab
        if len(shown) > 10:
            lines.append("  ...")
    if not lines:
        return ""
    return ("讀到：\n" if zh else "What I read:\n") + "\n".join(lines)


BROWSER_STEP_TTL_S = 15 * 60


@dataclass
class PendingBrowserStep:
    id: str
    approval: Any  # ApprovalRequest
    goal: str
    allowed_hosts: tuple[str, ...]
    zh: bool
    created: datetime
    approved: tuple[Any, ...] = ()  # the earlier steps of this request that were approved and pressed


SIGNIN_TTL_S = 15 * 60
CHAT_LOOP_MAX_S = 200.0  # one chat task; the owner is waiting, and a longer job is better asked in parts
CHAT_LOOP_GRACE_S = 75.0  # past the loop's own limit, how long chat still waits before it answers without it
CALENDAR_LIST_MAX = 12  # saved items named in one "which one?" reply
AGENT_QUESTION_TTL_S = 15 * 60  # an agent-loop question takes the owner's next message only for this long
_LOOP_STOP_WORDS = ("stop", "cancel", "停", "取消")
_NO_FILL_TYPES = frozenset({"password", "file", "hidden", "submit", "button", "image", "reset"})


def _form_words(text: str) -> str:
    return " ".join(re.sub(r"[_\-:*]+", " ", (text or "").casefold()).split())


def _match_form_control(controls: Any, key: str) -> Any:
    """The one form box that a field key names, by its label or name: an exact match first, then a box whose
    label holds the key's words. None when no box or more than one box fits (the owner fills it)."""
    want = _form_words(key)
    if not want:
        return None
    boxes = [c for c in controls if c.kind in ("input", "select")]
    exact = [c for c in boxes if want in (_form_words(c.label), _form_words(c.name))]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    loose = [c for c in boxes if want in _form_words(c.label) or (c.name and want in _form_words(c.name))]
    return loose[0] if len(loose) == 1 else None


@dataclass
class PendingSignIn:
    """A site that needs the owner to sign in by hand before the agent can carry on (login stays T3)."""
    id: str
    site_name: str
    start_url: str                 # the site's own page, opened when no sign-in tab is left
    signin_url: str | None         # the sign-in page the agent was sent to, if known
    site_hosts: tuple[str, ...]
    signin_hosts: tuple[str, ...]
    goal: str | None               # the task to carry on after the hand-back (None: only sign in)
    target_url: str | None
    zh: bool
    created: datetime
    kind: str = "sign_in"          # "browser": connection failed; "your_step": owner-only T3 step
    step: str = ""                 # what the owner's step is, in fixed words (your_step only)


def signin_card(p: PendingSignIn, *, note: str = "") -> dict[str, Any]:
    """The sign-in card (dashboard) and its words (Discord). Buttons: open the page, I've signed in, cancel."""
    zh = p.zh
    if p.kind == "browser":
        return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": note or signin_text(p),
                "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
                "open_label": "打開 Agent Chrome" if zh else "Open Agent Chrome",
                "done_label": "再試" if zh else "Retry", "cancel_label": "取消" if zh else "Cancel",
                "done_text": "搞掂" if zh else "done", "cancel_text": "取消" if zh else "cancel"}
    if p.kind == "your_step":
        msg = (f"呢一步要你自己做：{p.step}（{p.site_name}）。我唔會代你做（T3）。撳「打開頁面」，想做就自己做，"
               "然後撳「我做完」或者回覆「搞掂」。" if zh else
               f"This step is yours: {p.step} on {p.site_name}. I never do it for you (T3). Press \"Open the page\", "
               "do it yourself if you want to, then press \"I've done it\" or reply \"done\".")
        return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": (note + "\n" + msg).strip() if note else msg,
                "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
                "open_label": "打開頁面" if zh else "Open the page", "done_label": "我做完" if zh else "I've done it",
                "cancel_label": "唔做" if zh else "Not now", "done_text": "搞掂" if zh else "done",
                "cancel_text": "取消" if zh else "cancel"}
    if zh:
        msg = (f"{p.site_name} 要你自己登入（我唔會打密碼或者驗證碼）。撳「打開登入頁」，喺 Agent Chrome 登入，"
               "然後撳「我登入咗」或者回覆「登入咗」，我會檢查再繼續。")
    else:
        msg = (f"{p.site_name} needs you to sign in yourself (I never type passwords or codes). Press "
               "\"Open sign-in page\", sign in in Agent Chrome, then press \"I've signed in\" or reply \"done\". "
               "I check it before I carry on.")
    return {"id": p.id, "site": p.site_name, "kind": p.kind, "message": (note + "\n" + msg).strip() if note else msg,
            "goal": p.goal or "", "expires_in_min": SIGNIN_TTL_S // 60,
            "open_label": "打開登入頁" if zh else "Open sign-in page",
            "done_label": "我登入咗" if zh else "I've signed in", "cancel_label": "取消" if zh else "Cancel",
            "done_text": "登入咗" if zh else "I've signed in", "cancel_text": "取消登入" if zh else "cancel sign in"}


_AUTH_BLOCK_RE = re.compile(r"authentication|sign[\s-]*in|log[\s-]*in|login|password|credential|identity|登入",
                            re.IGNORECASE)
_T3_STEP_WORDS = (("confirm", "confirming the registration", "確認登記"), ("pay", "the payment", "付款"),
                  ("drop", "dropping the course", "退修"), ("withdraw", "the withdrawal", "退出"),
                  ("submit", "the final submit", "最後提交"))


def _t3_step_words(reason: str, *, zh: bool) -> str:
    """Fixed words for the owner's step, picked by code from the block reason (never page text)."""
    low = (reason or "").lower()
    for key, en, zh_w in _T3_STEP_WORDS:
        if key in low:
            return zh_w if zh else en.capitalize()
    return "呢個受保護步驟" if zh else "This protected step"


def signin_text(p: PendingSignIn) -> str:
    """The same hand-off in words, for Discord (no buttons there): open, sign in by hand, reply done."""
    if p.kind == "browser":
        return (f"連唔到 Agent Chrome。要我打開 {p.site_name} 嗎？回覆「好」，準備好就講「搞掂」再試。"
                if p.zh else f"I couldn't connect to Agent Chrome. Open {p.site_name} in it? "
                'Reply "yes" to open it, then "done" when ready to retry.')
    if p.kind == "your_step":
        return (f"呢一步要你自己做：{p.step}。回覆「開登入頁」我會喺 Agent Chrome 打開嗰頁，你做完回覆「搞掂」。" if p.zh else
                f"This step is yours: {p.step}. Reply \"open sign in\" and I bring that page up in Agent Chrome on "
                "your PC; do it yourself, then reply \"done\".")
    if p.zh:
        return (f"{p.site_name} 要你自己登入。回覆「開登入頁」我會喺你部電腦嘅 Agent Chrome 打開登入頁；"
                "你自己登入，然後回覆「登入咗」。回覆「取消登入」就唔做。")
    return (f"{p.site_name} needs you to sign in yourself. Reply \"open sign in\" and I bring the sign-in page up in "
            "Agent Chrome on your PC; sign in there by hand, then reply \"done\". Reply \"cancel sign in\" to stop.")


def browser_step_arguments(approval: Any) -> dict[str, Any]:
    """The exact call the owner approves; the signed card carries these and they are compared again."""
    return {
        "url": approval.url,
        "snapshot_hash": approval.snapshot_hash,
        "action_kind": approval.action_kind,
        "control_n": approval.control_n,
        "control_kind": approval.control_kind,
        "control_label": approval.control_label,
        "value": approval.value,
        "point": list(approval.point) if approval.point else None,
        "occurrence": approval.occurrence,
    }


def browser_step_offer(step: PendingBrowserStep) -> dict[str, Any]:
    from secretary.agent_loop.site_goal import step_words

    a = step.approval
    what = f"{step_words(a)} on {read_url(a.url)[1]}"
    why = f" ({a.reason})" if a.reason else ""
    return {
        "action_type": "browser_step",
        "target": step.id,
        "arguments": browser_step_arguments(a),
        "diff_summary": f"{what}{why}. Only this one step; the page and the element are checked again first.",
        "question": ("要唔要我喺你個 Agent Chrome 做呢一步？" if step.zh else
                     "Should I do this one step in your Agent Chrome?"),
        "approve_label": "做呢一步" if step.zh else "Do this step",
        "cancel_label": "唔好" if step.zh else "Not now",
    }


def _portal_reply(res: Any, *, zh: bool, card: bool) -> str:
    """The chat answer for a browser run, built by code from what happened and what was read."""
    steps_n = len(res.steps)
    found = _portal_findings(res.extracted, zh=zh)
    note = _portal_model_note(res.answer, res.suspicious)
    if res.status == "done":
        head = f"已完成（{steps_n} 步）。" if zh else f"Done ({steps_n} steps)."
        if "read_finished" in (res.reason or ""):
            head = "讀完咗頁面資料。" if zh else "I read the page data."
        if res.reason == "pressed":  # the answer itself says what was pressed and what the page then showed
            head = ""
        return "\n".join(x for x in (head, found, note) if x)
    if res.status == "unverified":
        head = (f"我搵到答案，但證明唔到，請自己核對（{steps_n} 步）。" if zh else
                f"I have an answer, but I could not prove it from the pages, so check it yourself ({steps_n} steps).")
        seen = (("未核實讀數：" if zh else "Unverified reading: ") + note) if note else ""
        return "\n".join(x for x in (head, seen, found) if x)
    if res.status == "needs_approval":
        req = res.approval_request
        what = ((f"「{req.control_label}」（{req.action_kind}）" if zh else f"'{req.control_label}' ({req.action_kind})")
                if req is not None else "")
        if card:
            head = (f"已停低等你決定（T2，第 {steps_n} 步）：{what} {res.reason}。睇吓張卡，批准咗我先會做呢一步。"
                    if zh else
                    f"Paused for your OK (T2, step {steps_n}): {what} {res.reason}. "
                    "Check the card: I do this one step only if you approve it.")
        else:
            head = (f"已停低等你決定（T2，第 {steps_n} 步）：{what} {res.reason}。個分頁仲開住喺嗰一步，你可以自己撳。"
                    if zh else
                    f"Paused for your OK (T2, step {steps_n}): {what} {res.reason}. "
                    "The tab is still open at that step, so you can press it yourself.")
        return "\n".join(x for x in (head, found) if x)
    if res.status == "signed_out":
        return ("呢個網站要你先登入（登入屬於 T3，我唔會代你打密碼）。我停喺登入頁等你。"
                if zh else
                "You need to sign in first (login is T3, so I never type it). I paused at the sign-in page.")
    if res.status == "blocked":
        return f"已攔截 T3／受保護操作：{res.reason}" if zh else f"Blocked a protected/T3 action: {res.reason}"
    why = {"stuck": ("我搵唔到下一步" if zh else "I could not find the next step"),
           "max_steps": ("步數用晒" if zh else "I used up the steps for one run"),
           "error": ("頁面出錯" if zh else "the page gave an error")}.get(res.status, res.status)
    tail = (f"未完成（{why}，{steps_n} 步）。" if zh else f"Did not finish ({why}, {steps_n} steps).")
    return "\n".join(x for x in (tail, found, _portal_help_line(res.reason, zh=zh)) if x)


# A question of the owner's own is a new request, not the answer to what a waiting task asked.
_OWN_QUESTION_RE = re.compile(
    r"^\W*(?:(?:and|but|so|also|ok(?:ay)?|wait|by the way)\b\W*)*(?:what|when|where|which|who|whose|why|how)\b.*[?？]\s*$"
    r"|(?:幾時|邊個|邊度|點解|幾多|乜嘢|咩).*[?？]\s*$", re.IGNORECASE | re.DOTALL)
# Imperative task starters that indicate a brand-new request rather than an answer to ask_user.
_NEW_TASK_IMPERATIVE_RE = re.compile(
    r"^\W*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:give\s+me|show\s+me|tell\s+me|wrap\s+up|summari[sz]e|list\b|set\s+up|create\b|make\b|draft\b|send\b|"
    r"export\b|compare\b|review\b|find\b|search\b|look\s+around|check\s+(?:my|the\s+older|if|whether|for))\b"
    r"|^(?:俾我|幫我|總結|列出|整理|睇下)",
    re.IGNORECASE,
)
_DIRECT_ANSWER_CUE_RE = re.compile(
    r"^\W*(?:yes|yeah|yep|no|nope|nah|ok(?:ay)?|sure|ignore|skip|leave\s+it|never\s+mind|cancel|stop|"
    r"none|neither|both|all\s+of\s+them|either|first|second|third|last|the\s+\w+(?:\s+\w+)?\s+one|"
    r"https?://|好|唔好|唔使|跳過|忽略|停|全部|第一個|第二個)",
    re.IGNORECASE,
)
_QUESTION_STOP_WORDS = frozenset({
    "what", "which", "where", "when", "would", "should", "could", "want", "like", "next", "with",
    "this", "that", "from", "into", "about", "there", "their", "your", "have", "been", "please",
    "check", "open", "look", "site", "page", "link", "url", "urls", "next",
})


def _answers_pending_question(user_text: str, pending_question: str) -> bool:
    """True only when user_text plausibly answers a waiting ask_user question instead of starting a new task."""
    text = (user_text or "").strip()
    if not text:
        return False
    if text.lower() in _LOOP_STOP_WORDS:
        return True
    if _OWN_QUESTION_RE.search(text):
        return False
    if _DIRECT_ANSWER_CUE_RE.search(text):
        return True
    if _NEW_TASK_IMPERATIVE_RE.search(text):
        return False
    # Long multi-clause instructions are almost always a new task unless they echo a concrete choice from the question.
    words = re.findall(r"[A-Za-z0-9_\-]+", text.lower())
    if len(words) > 12:
        q_words = {
            w for w in re.findall(r"[A-Za-z0-9_\-]+", (pending_question or "").lower())
            if len(w) >= 4 and w not in _QUESTION_STOP_WORDS
        }
        if not (set(words) & q_words):
            return False
    return True


# Words that point at an earlier answer without naming anything in it.
_NAMELESS_RE = re.compile(r"\b(?:any|every|some)(?:thing|one)?\b|\b(?:all|each|both|none|of|it|its|they|them|those|these|that|this|"
                          r"the|ones?|you|your|i|find|found|show\w*|said|say|list\w*|answers?|results?|items?|things?|above|"
                          r"for|me|why|evidence|source|sources|proof|reason|reasons)\b"
                          r"|[^\w]+|呢啲|嗰啲|全部|所有|佢哋|佢|呢個|嗰個|點解|證據|來源", re.IGNORECASE)
_WHY_CUE_RE = re.compile(r"\b(?:why|evidence|source|sources|proof|where\s+did\s+that\s+come\s+from)\b|點解|證據|來源", re.IGNORECASE)
_LOOK_AROUND_RE = re.compile(
    r"\b(?:look\s+around|check\s+around|go\s+(?:a\s+bit\s+)?further|usual\s+places|check\s+(?:the\s+)?sites?|"
    r"older\s+or\s+usually\s+ignored)\b|周圍睇|睇多啲", re.IGNORECASE,
)
_TODAY_ONLY_RE = re.compile(r"\btoday\b|今日|今天", re.IGNORECASE)
_TODAY_BROAD_RE = re.compile(r"\b(?:week|fortnight|month|upcoming|14[ -]?day|digest|overview)\b|今個禮拜|呢個禮拜|下個禮拜|未來", re.IGNORECASE)
_SKIPPED_OR_WAITING_RE = re.compile(
    r"\b(?:skipped|waiting\s+on\s+me|waiting\s+for\s+me|blocked|wrap\s+up)\b|跳過|等我|總結", re.IGNORECASE,
)


def _is_nameless_why_search(user_text: str, query: str) -> bool:
    """True when a SearchMemoryIntent is actually a nameless 'show me why' follow-up rather than a keyword search."""
    if not _WHY_CUE_RE.search(user_text or ""):
        return False
    rem_user = _NAMELESS_RE.sub("", user_text or "").strip()
    rem_query = _NAMELESS_RE.sub("", query or "").strip()
    return not rem_user or not rem_query


# Views of what is already saved; none of them opens a site.
_SAVED_VIEWS = (ReadDeadlinesIntent, ShowGradesIntent, ShowDigestIntent, ShowTimelineIntent, SearchMemoryIntent)


def _names_site(text: str, name: str) -> bool:
    """The owner wrote this site's own name as a word ("anything on Canvas about ...")."""
    name = " ".join((name or "").split())
    return len(name) >= 3 and re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", text or "", re.I) is not None


_NAMED_GOAL_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open|go\s+to|check|look\s+(?:at|in)|use|browse)\s+"
    r"(?:my\s+|the\s+)?(?P<site>[\w@.\- ]{2,40}?)\s*(?:,\s*|\s+)(?:and|to|then)\s+(?P<goal>.{3,300}?)\s*[.!?]*\s*$",
    re.IGNORECASE)
_ON_SITE_RE = re.compile(r"\b(?:on|in|from|at|via|using)\s+(?:my\s+|the\s+)?(?:polyu\s+)?(?P<site>[A-Za-z][\w\-]{1,30})\b",
                         re.IGNORECASE)
_LOCAL_DATA_RE = re.compile(r"\b(?:due|deadlines?|mails?|emails?|inbox|announcements?)\b|截止|死線|電郵", re.IGNORECASE)
_TASK_VERB_RE = re.compile(r"\b(?:find|recommend|suggest|search|look\s+for|list|show|check|get|read|browse|pick)\b|搵|推薦|睇",
                           re.IGNORECASE)
# "show my timetable", "what's my class schedule", "我嘅課表": the class timetable, read from eStudent.
_TIMETABLE_ASK_RE = re.compile(r"\btime\s*tables?\b|\bclass(?:es)?\s+schedules?\b|\bschedule\s+of\s+classes\b|"
                               r"課表|時間表|上堂時間", re.IGNORECASE)
# Not a read of the timetable: a clash check, a file, a date choice, an item, a pasted address or a change.
_TIMETABLE_NOT_RE = re.compile(
    r"\b(?:clash(?:es)?|conflicts?|ics|import|export|file|due|deadlines?|date|use|keep|trust|prefer|add|drop|swap|"
    r"change|register|enrol|enroll|study|revision|plan)\b|https?://|#\d|撞|衝突|匯入|截止|日期|加入|退修|溫書|溫習|讀書|排", re.IGNORECASE)
_WRITE_GOAL_RE = re.compile(
    r"\b(?:add|register|enrol|enroll|submit|swap|drop|withdraw|pay|apply|book|save|send|upload|cart|accept|"
    r"confirm|change|update|delete|remove|reserve)\b|加入|報名|提交|退修|付款|登記|預約|刪除",
    re.IGNORECASE)


def _finish_read(res: Any, goal: str) -> Any:
    """A read goal ("show my timetable") whose page data was read is finished, even if the agent then found
    nothing more to press: the table is the answer. A goal that changes something is never finished this way."""
    read = set(res.extracted or {}) - {"page_end"}  # the last page's title alone is not page data
    if res.status in ("stuck", "max_steps", "error") and read and not _WRITE_GOAL_RE.search(goal or ""):
        res.status = "done"
        res.reason = (res.reason + "; " if res.reason else "") + "read_finished"
    return res


def _portal_help_line(reason: str, *, zh: bool) -> str:
    """A plain line for why the browser agent could not go further (never an exception name alone)."""
    r = reason or ""
    if "vision_off" in r:
        return ("睇畫面嘅助手（vision model）未開，所以我只可以讀頁面文字。喺 Settings → Model → Screen-reading helper 開佢再試。"
                if zh else
                "The screen-reading helper (vision model) is off, so I could only use the page's text. Start it in "
                "Settings → Model → Screen-reading helper, then ask again.")
    if "injection" in r:
        return ("嗰頁有啲字扮指令叫 AI 做嘢，所以我停咗，冇跟佢做。" if zh else
                "A page there held text that tries to give orders to an AI, so I stopped and did not follow it.")
    return ""


def _portal_model_note(answer: str, suspicious: int) -> str:
    """The model's own summary, only when nothing about it looked odd, with links removed."""
    if suspicious or not answer:
        return ""
    return _NOTE_URL_RE.sub("", answer).strip()[:600]


_IN_N_RE = re.compile(r"\bin\s+(\d{1,3}|a|an|one|two|three)\s+(day|week|month)s?\b", re.I)
_ZH_MD_RE = re.compile(r"(\d{1,2})月(\d{1,2})[日號]")


from secretary.domain import ItemRow  # noqa: E402 - the owner's reminders are stored as items
from secretary import watch as watch_mod  # noqa: E402


def reminder_due(when_text: str, *, now: datetime, tz: Any) -> tuple[datetime | None, bool]:
    """The day (and time, when stated) of an owner's reminder. A day without a year that has passed this year is
    next year's. None when no day can be read; never a guess."""
    from secretary.pipeline.deadlines import resolve_relative_date
    from secretary.pipeline.extract import _extract_clock_time, parse_due

    v = re.sub(r"^\s*(?:on|by|at|before)\s+", "", when_text or "", flags=re.I).strip(" .,")
    today = now.astimezone(tz).date()
    clock = _extract_clock_time(v)
    day = None
    m = _IN_N_RE.search(v)
    if m:
        n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}.get(m.group(1).lower())
        n = n if n is not None else int(m.group(1))
        unit = m.group(2).lower()
        day = today + timedelta(days=n * (7 if unit == "week" else 30 if unit == "month" else 1))
    z = _ZH_MD_RE.search(v)
    if day is None and z:
        try:
            day = date(today.year, int(z.group(1)), int(z.group(2)))
        except ValueError:
            return None, False
        if day < today:
            day = day.replace(year=today.year + 1)
    if day is None:
        day = resolve_relative_date(v, today, skip_if_explicit=True)
    if day is None:
        if not re.search(r"\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec", v, re.I):
            return None, False
        dt, known = parse_due(v, tz=tz, reference=now, evidence=v, source_text=v)
        if dt is None:
            return None, False
        if dt.date() < today and not re.search(r"\b\d{4}\b", v):
            try:
                dt = dt.replace(year=dt.year + 1)
            except ValueError:
                return None, False
        return dt, known
    if clock is not None:
        return datetime(day.year, day.month, day.day, clock[0], clock[1], tzinfo=tz), True
    return datetime(day.year, day.month, day.day, tzinfo=tz), False


def mail_accuracy_text(conn: sqlite3.Connection, *, zh: bool = False) -> str:
    """Mail sorting on the owner's real mail, from what he checked himself ([Real]). Counts only: no sender,
    subject or text."""
    def one(sql: str, *args: Any) -> int:
        row = conn.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0

    real = "r.label = 'real'"
    read = one(f"SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id WHERE {real} AND s.kind = 'outlook'")
    skipped = one(f"SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id WHERE {real} "
                  "AND s.kind = 'outlook' AND r.filtered_reason IS NOT NULL")
    ok = one(f"SELECT COUNT(*) FROM triage_label t JOIN raw_item r ON r.id = t.raw_item_id WHERE {real} "
             "AND t.verdict = 'correct_skip'")
    bad = one(f"SELECT COUNT(*) FROM triage_label t JOIN raw_item r ON r.id = t.raw_item_id WHERE {real} "
              "AND t.verdict = 'wrong_skip'")
    should_skip = one("SELECT COUNT(*) FROM correction WHERE kind = 'should_skip' AND undone_at IS NULL")
    retype = one("SELECT COUNT(*) FROM correction WHERE kind = 'retype' AND undone_at IS NULL")
    checked = ok + bad
    if zh:
        if not read:
            return "仲未讀過你嘅真電郵，所以未有真數字。收一次信先，再喺 Settings → Skipped mail 檢查幾封。"
        lines = [f"你嘅真電郵 [Real]：讀咗 {read} 封，skip 咗 {skipped} 封。"]
        lines.append(f"你檢查咗 {checked} 封 skip 咗嘅：{ok} 封啱，{bad} 封應該留低。" if checked else
                     "你仲未檢查過 skip 咗嘅信。去 Settings → Skipped mail — was this right? 揀幾封。")
        lines.append(f"留低嘅項目你改咗：{should_skip} 個應該 skip，{retype} 個類型唔啱。")
        return "\n".join(lines)
    if not read:
        return ("I haven't read any of your real mail yet, so there are no real numbers. Collect once, then check a "
                "few in Settings → Skipped mail — was this right?")
    lines = [f"On your real mail [Real]: I read {read} and skipped {skipped}."]
    if checked:
        pct = round(100 * ok / checked, 1)
        lines.append(f"You checked {checked} skipped mails: {ok} were right to skip ({pct}%), {bad} should have been "
                     "kept." + (" That is too few to call it a result; check about 50 for a fair number."
                                if checked < 50 else ""))
    else:
        lines.append("You haven't checked any skipped mail yet. Open Settings → Skipped mail — was this right? and "
                     "mark a few; this number then fills in.")
    lines.append(f"On kept items you corrected {should_skip} that should have been skipped and {retype} with the "
                 "wrong type.")
    return "\n".join(lines)


class _LazyBrowserStepController:
    """Opens/reuses an Agent Chrome tab lazily when a computer-use step tool actually runs.

    Every browser call runs in this task's own single thread. Playwright's objects work only in the thread that made
    them, while the app starts a task in one worker thread and continues it after an approval in another; and a thread
    with a live connection cannot open a second one, which a download or a form fill in the same task needs.

    Every call has a time limit (browser_worker.py), and while the task waits for the owner `suspend` takes the
    request guard off the tab, so the tab stays usable for the owner and for the next task."""

    STEP_LIMIT_S = 45.0
    OPEN_LIMIT_S = 75.0  # may also start Agent Chrome and connect to it
    TIDY_LIMIT_S = 5.0

    def __init__(self, service: "UnifiedChatService") -> None:
        self._svc = service
        self._inner: Any = None
        self._allowed: tuple[str, ...] = ()
        self._ctx_cm: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._reused_page: bool = False
        self._worker: Any = None
        self._suspended = False
        self._lost_page = False  # the connection was ended because the page stopped answering

    def _run(self, fn: Any, *args: Any, limit_s: float | None = None) -> Any:
        from secretary.agent_loop.browser_steps import UncertainActionError
        from secretary.collectors.browser_worker import BrowserStuckError, BrowserWorker

        if self._worker is None:
            self._worker = BrowserWorker()
        try:
            return self._worker.run(partial(fn, *args), limit_s or self.STEP_LIMIT_S)
        except BrowserStuckError:
            allowed, cm = self._allowed, self._ctx_cm
            if cm is not None:
                try:  # its driver is gone; this only tidies up, in the thread that made it
                    self._worker.run(lambda: cm.__exit__(None, None, None), self.TIDY_LIMIT_S)
                except Exception:  # noqa: BLE001
                    pass
            self._forget()
            self._allowed, self._lost_page = allowed, True
            raise UncertainActionError("The page stopped answering, so I let go of it. Open it again.") from None

    def _step(self, name: str, *args: Any, **kwargs: Any) -> Any:
        from secretary.agent_loop.tools import ToolExecutionError

        if self._lost_page:
            raise ToolExecutionError("The page stopped answering and was let go. Call open with its address first.")
        return self._run(self._checked, lambda: getattr(self._ensure(), name)(*args, **kwargs))

    def suspend(self) -> None:
        """The task now waits for the owner: leave the tab as an ordinary tab until the next step."""
        inner = self._inner
        if inner is None or self._suspended:
            return
        self._suspended = True
        try:
            self._run(inner.surface.detach)
        except Exception:  # noqa: BLE001 - the tab or Chrome is gone, and the guard with it
            pass

    def _checked(self, fn: Any) -> Any:
        """Run one step (in the browser thread). If Chrome or the tab was closed, end the task with that message
        instead of letting the planner look again and again at a page that is gone."""
        from secretary.agent_loop.tools import BrowserOfflineError

        try:
            return fn()
        except Exception:
            if self._browser is not None and not self._browser.is_connected():
                raise BrowserOfflineError("Agent Chrome was closed or stopped, so I stopped too. Start it in Settings, "
                                          "then ask me again.") from None
            if self._page is not None and self._page.is_closed():
                raise BrowserOfflineError("The tab I was working in was closed, so I stopped. Ask me again to restart.") from None
            raise

    @property
    def last_obs(self) -> Any:
        return self._inner.last_obs if self._inner is not None else None

    def _ensure(self, allowed_hosts: tuple[str, ...] | list[str] = (), target: str = "") -> Any:
        from secretary.agent_loop.browser_steps import BrowserStepController
        from secretary.agent_loop.tools import BrowserOfflineError, ToolExecutionError
        from secretary.collectors import cdp as cdp_mod

        allowed = tuple(h for h in (allowed_hosts or self._allowed) if h)
        if not allowed:
            raise ToolExecutionError("No page of the owner's Sites is open yet. Call open with the site and its link first.")
        host = read_url(target)[1] if target else None
        if (self._inner is not None and allowed == self._allowed
                and (not host or read_url(str(self._page.url))[1] == host)
                and (not host or cdp_mod.tab_answers(self._page))):
            if self._suspended:
                self._inner.surface.attach()
                self._suspended = False
            return self._inner
        self._suspended = False
        if self._browser is None:
            cm = self._svc._agent_browser()
            try:
                browser = cm.__enter__()
            except CDPConnectionError:
                try:
                    running = bool(cdp_mod.open_tabs(self._svc.settings.chrome_cdp_url))
                except CDPConnectionError:
                    running = False
                if running:  # Chrome lists its tabs, but one that is frozen keeps anything from connecting
                    raise BrowserOfflineError("Agent Chrome is open, but one of its tabs has stopped responding. Close the "
                                              "tab that is stuck (or restart Agent Chrome), then ask me again.") from None
                raise BrowserOfflineError("I could not reach Agent Chrome. Start it in Settings, then ask me again.") from None
            self._ctx_cm = cm
            self._browser = browser
        elif self._inner is not None:
            self._inner.surface.detach()
            self._inner = None
            self._close_blank_tab()
        bctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        existing = cdp_mod.find_signed_in_tab(bctx, (host,) if host else allowed)
        self._reused_page = existing is not None
        self._page = page = existing if existing is not None else bctx.new_page()
        self._allowed = allowed
        extra_danger = danger_words_from(self._svc.settings.portal_danger_words)
        surface = PlaywrightBrowserSurface(
            page,
            allowed_hosts=allowed,
            extra_danger=extra_danger,
            sso_auto=bool(getattr(self._svc.settings, "polyu_sso_auto", True)),
        )
        self._inner = BrowserStepController(surface, allowed_hosts=allowed)
        return self._inner

    def _close_blank_tab(self) -> None:
        """A tab this task opened for a page that never came. A tab of the owner's is never closed."""
        try:
            if self._page is not None and not self._reused_page and str(self._page.url).startswith("about:"):
                self._page.close()
        except Exception:  # noqa: BLE001 - already gone
            pass

    def open_url(self, url: str, allowed_hosts: tuple[str, ...] | list[str]) -> Any:
        self._lost_page = False
        return self._run(self._checked, lambda: self._ensure(allowed_hosts, url).open_url(url, allowed_hosts),
                         limit_s=self.OPEN_LIMIT_S)

    def look(self) -> Any:
        return self._step("look")

    def click(self, ctrl: Any, expected_hash: str, *, approved: bool = False) -> Any:
        return self._step("click", ctrl, expected_hash, approved=approved)

    def type_text(self, ctrl: Any, text: str, expected_hash: str, *, approved: bool = False) -> Any:
        return self._step("type_text", ctrl, text, expected_hash, approved=approved)

    def choose(self, ctrl: Any, option: str, expected_hash: str, *, approved: bool = False) -> Any:
        return self._step("choose", ctrl, option, expected_hash, approved=approved)

    def press_key(self, key: str, expected_hash: str, *, approved: bool = False, in_form: bool = False) -> Any:
        return self._step("press_key", key, expected_hash, approved=approved, in_form=in_form)

    def scroll(self, direction: str) -> Any:
        return self._step("scroll", direction)

    def back(self) -> Any:
        return self._step("back")

    def switch_tab(self, direction: str = "next") -> Any:
        return self._step("switch_tab", direction)

    def screenshot(self) -> bytes:
        return self._step("screenshot")

    def element_at(self, x: int, y: int) -> Any:
        return self._step("element_at", x, y)

    def click_at(self, x: int, y: int, expected_hash: str, expected_label: str, *, approved: bool = False) -> Any:
        return self._step("click_at", x, y, expected_hash, expected_label, approved=approved)

    def fill_at(self, x: int, y: int, text: str, expected_hash: str, expected_label: str, *, approved: bool = False) -> Any:
        return self._step("fill_at", x, y, text, expected_hash, expected_label, approved=approved)

    def close(self) -> None:
        if self._inner is not None and getattr(self._inner, "surface", None) is not None:
            detach = getattr(self._inner.surface, "detach", None)
            if callable(detach):
                try:
                    self._run(detach)
                except Exception:  # noqa: BLE001
                    pass
        if self._reused_page and self._page is not None:
            # Never close the user's own already-open tab; just detach our CDP connection.
            pass
        if self._ctx_cm is not None:
            try:
                self._run(self._close_blank_tab, limit_s=self.TIDY_LIMIT_S)
            except Exception:  # noqa: BLE001
                pass
        if self._ctx_cm is not None:
            try:
                self._run(self._ctx_cm.__exit__, None, None, None)
            except Exception:  # noqa: BLE001
                pass
        self._forget()

    def abort(self) -> None:
        """End the connection from another thread, so a step that is still running fails now."""
        if self._worker is not None:
            self._worker.end_connection()

    def _forget(self) -> None:
        self._ctx_cm = self._inner = self._browser = self._page = None
        self._reused_page = self._suspended = self._lost_page = False
        if self._worker is not None:
            self._worker.finish()
            self._worker = None
        self._allowed = ()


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
        # browser steps that wait for the owner's signed approval: id -> PendingBrowserStep (in memory:
        # the tab they belong to lives in this run of Agent Chrome)
        self._browser_steps: dict[str, PendingBrowserStep] = {}
        # sites waiting for the owner to sign in by hand: id -> PendingSignIn (newest one is the live one)
        self._signins: dict[str, PendingSignIn] = {}
        # general agent loop tasks and cancellation tokens (in memory, per running process)
        self._agent_tasks: dict[str, Any] = {}
        self._agent_browser_controllers: dict[str, Any] = {}
        self._agent_browser_since: dict[str, float] = {}
        self._cancel_tokens: dict[str, Any] = {}
        self._pause_controllers: dict[str, Any] = {}
        self._paused_task_id: str | None = None
        self._waiting_user_task_id: str | None = None
        self._waiting_question_text: str = ""
        self._waiting_since: dict[str, datetime] = {}
        self._session_skipped: list[str] = []
        self._session_waiting: list[str] = []
        self._recent_turns: list[tuple[str, str]] = []
        self._last_user_text = ""
        self._route_context = ""
        self._grade_context = False
        self._last_open: tuple[str, ...] = ()
        self._last_view: dict[str, Any] | None = None  # the saved list the previous message was answered with
        self._grade_offer: tuple[datetime, str, str] | None = None

    def _model_ready(self) -> bool:
        if self.llm is None:
            return False
        return not (callable(getattr(self.llm, "offline", None)) and self.llm.offline())

    def _remember_turn(self, user_text: str, reply_text: str) -> None:
        u = " ".join((user_text or "").split())[:400]
        a = " ".join((reply_text or "").split())[:400]
        if not u or not a:
            return
        if self._recent_turns and self._recent_turns[-1] == (u, a):
            return
        self._recent_turns.append((u, a))
        if len(self._recent_turns) > 3:
            self._recent_turns = self._recent_turns[-3:]

    def note_chat_turn(self, user_text: str, reply_text: str) -> None:
        """Keep the latest owner message and reply so the next turn can follow the conversation."""
        self._remember_turn(user_text, reply_text)

    def _recent_context_text(self) -> str:
        lines: list[str] = []
        for u, a in self._recent_turns[-3:]:
            lines.append(f"User: {u}")
            lines.append(f"Assistant: {a}")
        return "\n".join(lines)[-1200:]

    def mail_client(self) -> MailClient:
        return self._mail_client or AutoOutlookClient(self.settings.chrome_cdp_url)

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz)

    # -- general agent loop --

    def cancel_run(self, run_id: str) -> bool:
        tok = self._cancel_tokens.get(run_id)
        if tok is None:
            return False
        tok.cancel()
        return True

    def pause_run(self, run_id: str) -> bool:
        pc = self._pause_controllers.get(run_id)
        if pc is None:
            return False
        pc.pause("owner_paused")
        return True

    def resume_run(self, run_id: str) -> bool:
        pc = self._pause_controllers.get(run_id)
        if pc is None:
            return False
        pc.resume()
        return True

    def _parse_cu_mode_prefix(self, text: str) -> tuple[str, str]:
        default_mode = str(getattr(self.settings, "computer_use_mode", "live") or "live")
        if default_mode not in ("live", "dry_run", "guide"):
            default_mode = "live"
        raw = (text or "").strip()
        m = re.match(r"^(dry[\s-]*run|guide(?:\s+me)?)\s*:\s*(.+)$", raw, re.IGNORECASE | re.DOTALL)
        if m:
            kind = "dry_run" if m.group(1).lower().startswith("dry") else "guide"
            return kind, m.group(2).strip()
        return default_mode, raw

    def should_use_agent_loop(self, user_text: str, envelope: IntentEnvelope) -> bool:
        """True only for open/uncertain prompts (or simple computer commands) when the loop is enabled."""
        if isinstance(envelope.parsed, OpenSitesIntent):
            self._drop_waiting_question()
            return False
        if not getattr(self.settings, "agent_loop_enabled", True):
            return False
        if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", user_text or ""):
            return False  # bare punctuation ("?", "...") never triggers a browser crawl
        if getattr(self.settings, "computer_use_enabled", True):
            from secretary.agent_loop.fast_commands import parse_simple_computer_command

            _mode, stripped = self._parse_cu_mode_prefix(user_text)
            if parse_simple_computer_command(stripped) is not None:
                return True
        if self.llm is None:
            return False
        if callable(getattr(self.llm, "offline", None)) and self.llm.offline():
            return False
        parsed = envelope.parsed
        waiting = self._waiting_user_task_id
        if waiting and waiting in self._agent_tasks:
            asked = self._waiting_since.get(waiting)
            fresh = asked is not None and (self._now() - asked).total_seconds() <= AGENT_QUESTION_TTL_S
            stop = user_text.strip().lower() in _LOOP_STOP_WORDS
            answers_q = _answers_pending_question(user_text, self._waiting_question_text)
            if fresh and answers_q and (stop or isinstance(parsed, GeneralHelpIntent)
                          or float(getattr(envelope, "confidence", 1.0)) < 1.0):
                return True
            # The owner moved on to another request (or the question is old): drop the waiting question
            # instead of swallowing this message as its answer.
            self._drop_waiting_question()
        if self._paused_task_id and self._paused_task_id in self._agent_tasks:
            if user_text.strip().lower() in ("resume", "continue", "keep going", "繼續"):
                return True
        if not isinstance(parsed, GeneralHelpIntent):
            return False
        if parsed.topic == "capabilities":
            return False
        if float(getattr(envelope, "confidence", 1.0)) >= 1.0:
            return False
        if greeting_reply(user_text, envelope.reply_language):
            return False
        stripped = (user_text or "").strip()
        if (len(stripped.split()) == 1
                and not re.search(r"https?://|\d", stripped)
                and len(re.findall(r"[\u4e00-\u9fff]", stripped)) < 2
                and not self._route_context):
            return False  # a lone "hi" is small talk; "yes" after a question can continue the task
        return True

    def _keep_agent_browser(self, task_id: str, ctrl: Any) -> None:
        """Hold a paused task's browser for its next step, with the tab left free meanwhile."""
        if hasattr(ctrl, "suspend"):
            ctrl.suspend()
        self._agent_browser_controllers[task_id] = ctrl
        self._agent_browser_since[task_id] = time.monotonic()

    def _drop_stale_agent_browsers(self) -> None:
        """Let go of the browser of a task whose card or question can no longer be answered."""
        for task_id, since in list(self._agent_browser_since.items()):
            if task_id not in self._agent_browser_controllers:
                self._agent_browser_since.pop(task_id, None)
            elif time.monotonic() - since > AGENT_QUESTION_TTL_S:
                self._agent_browser_since.pop(task_id, None)
                self._agent_tasks.pop(task_id, None)
                ctrl = self._agent_browser_controllers.pop(task_id)
                if hasattr(ctrl, "close"):
                    ctrl.close()

    async def _loop_in_thread(self, fn: Any, *args: Any, token: Any, ctx: Any, on_event: Any = None, **kwargs: Any) -> Any:
        """Run the agent loop in a worker thread, and answer the owner even if a step inside it never ends.

        The loop keeps its own time limit between steps; this is the limit around it. None means it was given up:
        the task is told to stop and its browser connection is ended, so nothing goes on in the background."""
        work = asyncio.ensure_future(asyncio.to_thread(fn, *args, cancel_token=token, on_event=on_event,
                                                       max_seconds=CHAT_LOOP_MAX_S, **kwargs))
        done, _ = await asyncio.wait({work}, timeout=CHAT_LOOP_MAX_S + CHAT_LOOP_GRACE_S)
        if done:
            return work.result()
        token.cancel()
        work.add_done_callback(lambda f: f.cancelled() or f.exception())  # its late result or error is not used
        steps = getattr(ctx, "browser_steps", None)
        if hasattr(steps, "abort"):
            steps.abort()
        return None

    def _drop_waiting_question(self) -> None:
        waiting = self._waiting_user_task_id
        if waiting:
            self._agent_tasks.pop(waiting, None)
            self._waiting_since.pop(waiting, None)
            ctrl = self._agent_browser_controllers.pop(waiting, None)
            if ctrl is not None and hasattr(ctrl, "close"):
                ctrl.close()
        self._waiting_user_task_id = None
        self._waiting_question_text = ""

    def _loop_portal_actor(self, site: dict[str, Any], goal: str, url: str | None) -> str:
        """An approved browse step that changes something: the agent loop runs it. It still pauses on
        its own exact-step card for each control that changes something, and T3 stays blocked."""
        if not self.allow_network:
            return "Nothing was changed: live browser actions are off here."
        target_url = url or str(site.get("start_url") or "")
        zh = bool(re.search(r"[\u3400-\u9fff]", goal or ""))
        try:
            intent = RunPortalGoalIntent(url=target_url, goal=(goal or "")[:400],
                                         reply_language="zh-HK" if zh else "en")
        except ValueError:
            return "Nothing was changed: that site's address or the step was not valid."
        conn = connect(self.db_path)
        try:
            text, offer, _signin = self._run_portal_goal_full(conn, intent, self._now())
        finally:
            conn.close()
        if offer is not None:
            text += ("\n講「繼續瀏覽器步驟」攞下一張批准卡。" if zh else
                     "\nSay \"continue browser step\" to get the approval card for the next step.")
        return text

    def _loop_download_fetcher(self, site: dict[str, Any], args: Any) -> tuple[str, bytes]:
        """Fetch one file from an approved site with the owner's own Agent Chrome session (read only, GET)."""
        from secretary.agent_loop.gate import _site_allowed_hosts
        from secretary.agent_loop.tools import MAX_DOWNLOAD_BYTES, ToolExecutionError
        from secretary.collectors.portal.download import DownloadRefused, fetch_site_file

        if not self.allow_network:
            raise ToolExecutionError("Live downloads are off here.")
        url = (args.url or "").strip()
        if not url:
            raise ToolExecutionError(
                f"Which file? Open it on {site.get('name', 'the site')}, copy its address, and ask me again with it.")
        name, data = "", b""
        refused = ""  # kept until the connection is closed: connect_cdp reports any error raised inside as its own
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                bctx = browser.contexts[0] if browser.contexts else browser.new_context()
                try:
                    name, data = fetch_site_file(bctx.request, url, _site_allowed_hosts(site),
                                                 max_bytes=MAX_DOWNLOAD_BYTES)
                except DownloadRefused as exc:
                    refused = str(exc)
        except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused / timeout
            raise ToolExecutionError(f"Could not reach Agent Chrome ({type(exc).__name__}). Start it in Settings, "
                                     "then ask again.") from None
        if refused:
            raise ToolExecutionError(refused)
        return name or args.file_hint or "download.pdf", data

    def _loop_web_form_filler(self, site: dict[str, Any], args: Any, values: dict[str, str]) -> dict[str, Any]:
        """Fill an approved site's form in Agent Chrome and stop before Submit. Never types into a password,
        code or identity box (T3), never presses Enter, and leaves the tab open for the owner to check."""
        from secretary.agent_loop.gate import _site_allowed_hosts
        from secretary.agent_loop.tools import ToolExecutionError

        if not self.allow_network:
            raise ToolExecutionError("Live form filling is off here.")
        allowed = _site_allowed_hosts(site)
        target = args.target if str(args.target).startswith("http") else str(site.get("start_url") or "")
        if not is_site_url_allowed(target, allowed):
            raise ToolExecutionError("That form is outside the site's allowed hosts.")
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        filled, skipped = 0, []
        needs_signin = False
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                bctx = browser.contexts[0] if browser.contexts else browser.new_context()
                page = bctx.new_page()
                surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed, extra_danger=extra_danger,
                                                   sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                surface.goto(target)
                obs = surface.observe()
                needs_signin = obs.has_password
                for key, value in ({} if needs_signin else values).items():
                    ctrl = _match_form_control(obs.controls, key)
                    if ctrl is None or ctrl.tier == "T3" or (ctrl.type_attr or "").lower() in _NO_FILL_TYPES:
                        skipped.append(key)
                        continue
                    try:
                        if ctrl.kind == "select":
                            surface.choose(ctrl, value, approved=True)
                        else:
                            surface.fill(ctrl, value, approved=True)
                        filled += 1
                    except Exception:  # noqa: BLE001 - one box failed or the page tried to send: leave it
                        skipped.append(key)
        except Exception as exc:  # noqa: BLE001
            raise ToolExecutionError(f"Could not fill the form in Agent Chrome ({type(exc).__name__}).") from None
        if needs_signin:
            raise ToolExecutionError("That page asks you to sign in first. Sign in in Agent Chrome, then ask me again.")
        return {"filled_count": filled, "skipped": skipped}

    def _build_loop_context(
        self,
        user_text: str,
        *,
        via: str = "chat",
        unattended: bool = False,
        session: Any = None,
        mode: str = "live",
        browser_steps: Any = None,
    ) -> Any:
        from secretary.agent_loop.browser_steps import ComputerUseSession
        from secretary.agent_loop.tools import ToolContext

        def _portal_runner(site: dict[str, Any], goal: str, url: str | None) -> str:
            if not self.allow_network:
                return "Live browser reads are off here."
            target_url = url or str(site.get("start_url") or "")
            w = type("_W", (), {"start_url": target_url, "goal": goal, "site_name": site.get("name", "")})()
            return self.watch_read(w)

        cu_enabled = bool(getattr(self.settings, "computer_use_enabled", True))
        active_mode = mode if mode in ("live", "dry_run", "guide") else "live"
        sess = session if session is not None else ComputerUseSession(mode=active_mode)  # type: ignore[arg-type]

        if browser_steps is None and self.allow_network and cu_enabled:
            browser_steps = _LazyBrowserStepController(self)

        point_fn = None
        if self.allow_network and cu_enabled and (getattr(self.settings, "vision_base_url", "") or "").strip():
            def _point_fn(description: str, image_png: bytes, context_label: str) -> Any:
                from secretary.collectors.portal.vision_cua import ask_fara_point

                return ask_fara_point(
                    description, image_png, context_label=context_label,
                    base_url=str(self.settings.vision_base_url),
                )
            point_fn = _point_fn

        desktop_surface = None
        if cu_enabled and getattr(self.settings, "desktop_control_enabled", False) and os.name == "nt":
            try:
                from secretary.collectors.desktop import SafeDesktopSurface, Win32DesktopBackend

                desktop_surface = SafeDesktopSurface(
                    Win32DesktopBackend(),
                    allowed_apps=str(getattr(self.settings, "desktop_allowed_apps", "explorer,outlook,pdf,word")),
                    notes_dir=getattr(self.settings, "notes_dir", None),
                    extra_danger=danger_words_from(self.settings.portal_danger_words),
                )
            except Exception:  # noqa: BLE001 - UIA unavailable on non-Windows or headless session
                desktop_surface = None

        return ToolContext(
            db_path=self.db_path,
            settings=self.settings,
            llm=self.llm,
            now_fn=self._now,
            owner_request=user_text,
            via=via,
            unattended=unattended,
            portal_runner=_portal_runner if self.allow_network else None,
            portal_actor=self._loop_portal_actor if self.allow_network else None,
            download_fetcher=self._loop_download_fetcher if self.allow_network else None,
            web_form_filler=self._loop_web_form_filler if self.allow_network else None,
            session=sess,
            browser_steps=browser_steps,
            desktop_surface=desktop_surface,
            point_fn=point_fn,
            mode=active_mode,
            computer_use=cu_enabled,
            # Email is never sent from inside the loop: a send step becomes the usual signed Send email card.
        )

    def _saved_items_note(self) -> str:
        """What is already saved on this PC and due soon, so a broad question need not start from an empty page."""
        from secretary.agent_loop.tools import upcoming_lines
        from secretary.safety.untrusted import wrap_untrusted

        conn = connect(self.db_path)
        try:
            lines, _sources = upcoming_lines(conn, self._now(), limit=8)
        except sqlite3.Error:
            return ""
        finally:
            conn.close()
        if not lines:
            return ""
        return ("Already saved on this PC and due soon (from mail and sites read earlier). To use or cite these, call search "
                'with scope "deadlines" and query "upcoming":\n' + wrap_untrusted("\n".join(lines), source="saved:items"))

    def _loop_payload(self, res: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "task_id": res.task_id,
            "status": res.status,
            "mode": getattr(res.state, "mode", "live") if getattr(res, "state", None) is not None else "live",
            "steps": res.ledger.to_dicts(),
            "sources": res.sources,
        }
        ev = getattr(res, "evidence_verified", None)
        if ev is not None:
            payload["evidence_verified"] = ev
        if getattr(res, "evidence_checks", None):
            payload["evidence_checks"] = list(res.evidence_checks)
        if getattr(res, "guide_steps", None):
            payload["guide_steps"] = list(res.guide_steps)
        if getattr(res, "dry_run_plan", None):
            payload["dry_run_plan"] = list(res.dry_run_plan)
        if getattr(res, "step_timings", None):
            payload["step_timings"] = list(res.step_timings)
        return payload

    def _loop_send_offer(self, res: Any) -> IntentExecutionResult:
        """A loop step that sends email ends the loop with the ordinary signed Send email card (T2S): the same
        recipient, outbound and daily-limit checks, checked again when Send is clicked."""
        p = res.pending_approval
        args = dict(p.get("args") or {})
        self._agent_tasks.pop(res.task_id, None)
        payload = self._loop_payload(res)
        state = res.state
        conn = connect(self.db_path)
        try:
            prep = self._send_prep(conn, str(args.get("item_id") or ""), str(args.get("subject") or ""),
                                   str(args.get("body") or ""), state.owner_request if state else "", self._now())
        finally:
            conn.close()
        if isinstance(prep, str):
            draft = f"To: {args.get('to') or '(choose recipient)'}\nSubject: {args.get('subject')}\n\n{args.get('body')}"
            return IntentExecutionResult(summary_text=f"{prep}\n\nDraft (not sent):\n{draft}",
                                         card_tool_name="render_plan_progress", card_payload=payload)
        offer = {"action_type": "send_email", "target": str(args.get("item_id")), "arguments": prep.arguments,
                 "diff_summary": prep.diff_summary, "question": "Send this email?", "approve_label": "Send email",
                 "cancel_label": "Cancel", "email": prep.email, "warnings": list(prep.warnings)}
        return IntentExecutionResult(
            summary_text="Here is the email. Nothing is sent until you check it and click Send email.",
            card_tool_name="render_plan_progress", card_payload=payload, offer=offer)

    def _note_session_skipped(self, item: str) -> None:
        s = " ".join(str(item or "").split())[:220]
        if s and s not in self._session_skipped:
            self._session_skipped.append(s)
        if len(self._session_skipped) > 8:
            self._session_skipped = self._session_skipped[-8:]

    def _note_session_waiting(self, item: str) -> None:
        s = " ".join(str(item or "").split())[:220]
        if s and s not in self._session_waiting:
            self._session_waiting.append(s)
        if len(self._session_waiting) > 8:
            self._session_waiting = self._session_waiting[-8:]

    @staticmethod
    def _is_session_wrap_up(text: str) -> bool:
        t = text or ""
        if re.search(r"\b(?:wrap[\s-]*up|recap|session\s+summary)\b", t, re.I):
            return True
        hits = 0
        if re.search(r"\b(?:what\s+matters?|important|obligations?)\b", t, re.I):
            hits += 1
        if re.search(r"\b(?:skip(?:ped)?|left\s+out|couldn'?t\s+check)\b", t, re.I):
            hits += 1
        if re.search(r"\b(?:waiting\s+on\s+me|needs?\s+me|pending\s+on\s+me)\b", t, re.I):
            hits += 1
        return hits >= 2

    @staticmethod
    def _wrap_up_covers_all_parts(text: str) -> bool:
        t = text or ""
        has_matters = bool(re.search(r"\b(?:matter|due|deadline|obligation|upcoming|priorit(?:y|ies))\b|#\d+", t, re.I))
        has_skipped = bool(re.search(
            r"\b(?:skip(?:ped)?|could\s+not\s+load|couldn'?t\s+load|did\s+not\s+load|didn'?t\s+load|not\s+loaded|ignored|not\s+set\s+up|not\s+configured|unopened|left\s+out|off-host)\b",
            t,
            re.I,
        ))
        has_waiting = bool(re.search(
            r"\b(?:wait(?:ing)?|pending|choose|pick|confirm|approval|notes_dir|needs\s+you|your\s+turn|owner\s+action)\b",
            t,
            re.I,
        ))
        return has_matters and has_skipped and has_waiting

    def _build_session_wrap_up(self, recent_context: str = "") -> str:
        from secretary.agent_loop.tools import upcoming_lines

        conn = connect(self.db_path)
        try:
            up_lines, _ = upcoming_lines(conn, self._now(), limit=8)
        except sqlite3.Error:
            up_lines = []
        finally:
            conn.close()

        skipped = list(self._session_skipped)
        waiting = list(self._session_waiting)
        ctx_blob = "\n".join([recent_context or "", *(a for _, a in self._recent_turns)])
        ctx_low = ctx_blob.lower()
        if "no notes folder is set up" in ctx_low:
            if not any("notes" in s.lower() for s in skipped):
                skipped.append("Notes check skipped (no notes folder is set up).")
            if not any("notes_dir" in w.lower() for w in waiting):
                waiting.append("Set up NOTES_DIR in .env if you want your notes checked.")
        if "couldn't load the site" in ctx_low or "sites did not load" in ctx_low:
            if not any("load" in s.lower() for s in skipped):
                skipped.append("One or more school sites did not load in Agent Chrome.")
        if "calendar" in ctx_low and ("which one" in ctx_low or "which item" in ctx_low):
            if not any("calendar" in w.lower() for w in waiting):
                waiting.append("Choose one confirmed saved item to preview for calendar export.")

        sections: list[str] = []
        if up_lines:
            sections.append("**What matters (saved obligations due soon):**\n" + "\n".join(up_lines))
        else:
            sections.append("**What matters:**\n- No upcoming saved deadlines or events in the next 14 days.")
        if skipped:
            sections.append("**What was skipped:**\n" + "\n".join(f"- {s}" for s in skipped[:6]))
        else:
            sections.append("**What was skipped:**\n- Nothing was skipped in this session.")
        if waiting:
            sections.append("**What's waiting on you:**\n" + "\n".join(f"- {w}" for w in waiting[:6]))
        else:
            sections.append("**What's waiting on you:**\n- Nothing is waiting on your action right now.")
        return "\n\n".join(sections)

    def _record_session_findings(self, res: Any) -> None:
        state = getattr(res, "state", None)
        for item in list(getattr(state, "skipped_off_host", ()) or ()):
            self._note_session_skipped(str(item))
        ledger = getattr(res, "ledger", None)
        for e in list(getattr(ledger, "entries", ()) or ()):
            if e.tool == "open" and e.status in ("error", "uncertain", "blocked"):
                raw_url = str((e.args_summary or {}).get("url") or "").strip()
                host = ""
                if raw_url:
                    canon = normalize_url(raw_url)
                    if "://" in canon:
                        host = canon.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0]
                        if "@" in host:
                            host = host.rsplit("@", 1)[-1]
                        if host.startswith("["):
                            end = host.find("]")
                            host = host[1:end] if end > 1 else ""
                        else:
                            host = host.split(":", 1)[0]
                site_lbl = host or str((e.args_summary or {}).get("site") or "").strip() or "a configured site"
                self._note_session_skipped(f"Could not load {site_lbl} in Agent Chrome.")
            elif e.status == "skipped" and e.observation:
                self._note_session_skipped(e.observation)
        if res.status == "waiting_user":
            q = " ".join((getattr(res, "answer", "") or "").split())[:220]
            if q:
                self._note_session_waiting(q)
        elif res.status == "waiting_approval" and getattr(res, "pending_approval", None):
            p = res.pending_approval
            w = " ".join(f"{p.get('question') or p.get('diff_summary') or p.get('tool')}".split())[:220]
            if w:
                self._note_session_waiting(w)

    def _which_calendar_item(self, res: Any, user_text: str, recent_context: str) -> str | None:
        """The loop tried to write calendar entries itself and was refused: list the saved items the owner can choose from."""
        from secretary.agent_loop.gate import CALENDAR_BLOCK

        last = res.ledger.entries[-1] if res.ledger.entries else None
        if last is None or last.tool != "schedule" or last.status != "blocked" or last.observation != CALENDAR_BLOCK:
            return None
        return self._clarify_t2_sync(ExportCalendarIntent(), user_text, recent_context)

    def _loop_result_to_chat(self, res: Any) -> IntentExecutionResult:
        self._record_session_findings(res)
        if res.status == "waiting_user" and res.state is not None:
            self._agent_tasks[res.task_id] = res.state
            self._waiting_user_task_id = res.task_id
            self._waiting_question_text = getattr(res, "answer", "") or ""
            self._waiting_since[res.task_id] = self._now()
        elif self._waiting_user_task_id == res.task_id:
            self._waiting_user_task_id = None
            self._waiting_question_text = ""
        if res.status == "paused_user_input" and res.state is not None:
            self._agent_tasks[res.task_id] = res.state
            self._paused_task_id = res.task_id
        elif self._paused_task_id == res.task_id:
            self._paused_task_id = None
        p0 = res.pending_approval
        if (res.status == "waiting_approval" and p0 is not None and p0.get("tool") == "draft"
                and (p0.get("args") or {}).get("send")):
            return self._loop_send_offer(res)
        payload = self._loop_payload(res)
        if res.status == "waiting_approval" and res.state is not None and res.pending_approval is not None:
            self._agent_tasks[res.task_id] = res.state
            p = res.pending_approval
            offer = {
                "action_type": "agent_loop_step",
                "target": res.task_id,
                "arguments": {
                    "task_id": res.task_id,
                    "step": p["step"],
                    "tool": p["tool"],
                    "args": p["args"],
                    "args_display": p["args_display"],
                    "tier": p["tier"],
                    "target": p["target"],
                },
                "diff_summary": p["diff_summary"],
                "question": p["question"],
                "approve_label": "Approve",
                "cancel_label": "Cancel",
            }
            return IntentExecutionResult(
                summary_text=res.answer,
                card_tool_name="render_plan_progress",
                card_payload=payload,
                offer=offer,
            )
        return IntentExecutionResult(
            summary_text=res.answer,
            card_tool_name="render_plan_progress",
            card_payload=payload,
        )

    async def run_agent_loop_for_chat(
        self,
        user_text: str,
        run_id: str,
        on_event: Any = None,
        *,
        via: str = "chat",
        recent_context: str = "",
    ) -> IntentExecutionResult:
        from secretary.agent_loop.input_guard import PauseController
        from secretary.agent_loop.runner import CancellationToken, resume_agent_loop, run_agent_loop

        token = CancellationToken()
        pause_ctrl = PauseController()
        self._cancel_tokens[run_id] = token
        self._pause_controllers[run_id] = pause_ctrl
        mode, clean_text = self._parse_cu_mode_prefix(user_text)
        cu_enabled = bool(getattr(self.settings, "computer_use_enabled", True))
        keep_ctrl = False
        ctx: Any = None
        await asyncio.to_thread(self._drop_stale_agent_browsers)
        try:
            waiting_id = self._waiting_user_task_id
            paused_id = self._paused_task_id
            if waiting_id and waiting_id in self._agent_tasks:
                state = self._agent_tasks.pop(waiting_id)
                saved_ctrl = self._agent_browser_controllers.pop(waiting_id, None)
                self._waiting_user_task_id = None
                if user_text.strip().lower() in _LOOP_STOP_WORDS:
                    if saved_ctrl is not None and hasattr(saved_ctrl, "close"):
                        saved_ctrl.close()
                    return IntentExecutionResult(
                        summary_text="Stopped that task.",
                        card_tool_name="render_plan_progress",
                        card_payload={"task_id": state.task_id, "status": "cancelled",
                                      "steps": state.ledger.to_dicts(), "sources": state.ledger.all_sources()},
                    )
                self._waiting_since.pop(waiting_id, None)
                state.via = "discord" if "discord" in (via, state.via) else "chat"  # the stricter place wins
                ctx = self._build_loop_context(
                    state.owner_request, via=state.via, session=getattr(state, "session", None),
                    mode=getattr(state, "mode", mode), browser_steps=saved_ctrl,
                )
                res = await self._loop_in_thread(
                    resume_agent_loop, state, ctx, user_reply=user_text,
                    token=token, ctx=ctx, pause_controller=pause_ctrl, on_event=on_event,
                )
            elif paused_id and paused_id in self._agent_tasks and user_text.strip().lower() in (
                "resume", "continue", "keep going", "繼續",
            ):
                state = self._agent_tasks.pop(paused_id)
                saved_ctrl = self._agent_browser_controllers.pop(paused_id, None)
                self._paused_task_id = None
                state.via = "discord" if "discord" in (via, state.via) else "chat"
                ctx = self._build_loop_context(
                    state.owner_request, via=state.via, session=getattr(state, "session", None),
                    mode=getattr(state, "mode", mode), browser_steps=saved_ctrl,
                )
                res = await self._loop_in_thread(
                    resume_agent_loop, state, ctx, resume_from_pause=True,
                    token=token, ctx=ctx, pause_controller=pause_ctrl, on_event=on_event,
                )
            else:
                hist = (recent_context or "").strip() or self._recent_context_text()
                note_parts: list[str] = []
                if hist:
                    from secretary.safety.untrusted import wrap_untrusted

                    note_parts.append(
                        "Recent conversation, as background only: the owner's newest message is the task. Answer that message, "
                        "with steps of its own, and do not give an earlier answer again. (Use this to resolve follow-ups like 'them'/'it'; "
                        "reuse exact dates already observed in earlier turns rather than guessing a different year):\n"
                        + wrap_untrusted(hist, source="chat:history")
                    )
                if self._session_skipped:
                    note_parts.append("Skipped off-host or unlisted items in this session:\n- " + "\n- ".join(self._session_skipped))
                if self._session_waiting:
                    note_parts.append("Items waiting on the owner in this session:\n- " + "\n- ".join(self._session_waiting))
                if self._is_session_wrap_up(clean_text):
                    note_parts.append(
                        "The owner asked for a session wrap-up. Answer with all three parts: "
                        "(1) what matters, (2) what was skipped, and (3) what is waiting on the owner. "
                        "Do not call ask_user to re-ask pending questions."
                    )
                note = "\n\n".join(note_parts)
                ctx = self._build_loop_context(clean_text, via=via, mode=mode)
                saved = await asyncio.to_thread(self._saved_items_note)
                res = await self._loop_in_thread(
                    run_agent_loop, clean_text, ctx, token=token, ctx=ctx, pause_controller=pause_ctrl,
                    on_event=on_event, computer_use=cu_enabled, mode=mode, answer_on_stop=True, note="\n\n".join(x for x in (saved, note) if x),
                )
            is_wrap_up = self._is_session_wrap_up(clean_text)
            if res is None:
                if is_wrap_up:
                    wrap_text = await asyncio.to_thread(self._build_session_wrap_up, (recent_context or "").strip())
                    self._remember_turn(clean_text, wrap_text)
                    return IntentExecutionResult(
                        summary_text=wrap_text,
                        card_tool_name="render_plan_progress",
                        card_payload={"status": "done", "steps": [], "sources": []},
                    )
                keep_ctrl = True  # still held by the stuck step; its connection is already ended
                text = ("呢個要求用咗太耐，我停咗。可能有網頁冇回應；請再試一次，或者講明邊個網站。"
                        if _ZH_RE.search(user_text) else
                        "That took too long, so I stopped. A page or the AI helper did not answer in time. "
                        "Try again, or name the one site you want me to check.")
                return IntentExecutionResult(summary_text=text, card_tool_name="render_plan_progress",
                                             card_payload={"status": "stopped_limit", "steps": [], "sources": []})
            if is_wrap_up and (res.status == "waiting_user" or not self._wrap_up_covers_all_parts(getattr(res, "answer", "") or "")):
                wrap_text = await asyncio.to_thread(self._build_session_wrap_up, (recent_context or "").strip())
                self._remember_turn(clean_text, wrap_text)
                payload = self._loop_payload(res)
                payload["status"] = "done"
                return IntentExecutionResult(
                    summary_text=wrap_text,
                    card_tool_name="render_plan_progress",
                    card_payload=payload,
                )
            which = await asyncio.to_thread(self._which_calendar_item, res, clean_text, recent_context)
            if which:
                return IntentExecutionResult(summary_text=which, card_tool_name="render_plan_progress",
                                             card_payload={**self._loop_payload(res), "status": "done"})
            self._remember_turn(clean_text, getattr(res, "answer", "") or "")
            p0 = res.pending_approval
            is_send_handoff = (
                res.status == "waiting_approval" and p0 is not None and p0.get("tool") == "draft"
                and (p0.get("args") or {}).get("send")
            )
            if (
                res.status in ("waiting_approval", "waiting_user", "paused_user_input")
                and not is_send_handoff
                and ctx is not None
                and ctx.browser_steps is not None
            ):
                await asyncio.to_thread(self._keep_agent_browser, res.task_id, ctx.browser_steps)
                keep_ctrl = True
            return self._loop_result_to_chat(res)
        finally:
            if not keep_ctrl and ctx is not None and getattr(ctx, "browser_steps", None) is not None:
                if hasattr(ctx.browser_steps, "close"):
                    ctx.browser_steps.close()
            self._cancel_tokens.pop(run_id, None)
            self._pause_controllers.pop(run_id, None)

    def _execute_agent_loop_step(self, task_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from secretary.agent_loop.runner import resume_agent_loop

        state = self._agent_tasks.pop(task_id, None)
        saved_ctrl = self._agent_browser_controllers.pop(task_id, None)
        if state is None or state.pending_approval is None:
            if saved_ctrl is not None and hasattr(saved_ctrl, "close"):
                saved_ctrl.close()
            return {"ok": False, "message": "That agent-loop step is no longer waiting for approval."}
        p = state.pending_approval
        if (int(arguments.get("step", -1)) != int(p["step"])
                or str(arguments.get("tool", "")) != str(p["tool"])
                or dict(arguments.get("args") or {}) != dict(p["args"])):
            self._agent_tasks[task_id] = state
            if saved_ctrl is not None:
                self._agent_browser_controllers[task_id] = saved_ctrl
            return {"ok": False, "message": "Approval arguments did not match the paused step."}
        # The task keeps the limits of where it started: a Discord task stays a Discord task after approval.
        ctx = self._build_loop_context(
            state.owner_request,
            via=getattr(state, "via", "chat") or "chat",
            session=getattr(state, "session", None),
            mode=getattr(state, "mode", "live"),
            browser_steps=saved_ctrl,
        )
        keep_ctrl = False
        try:
            res = resume_agent_loop(state, ctx, approval_granted=True)
            p2 = res.pending_approval
            if (res.status == "waiting_approval" and p2 is not None and p2.get("tool") == "draft"
                    and (p2.get("args") or {}).get("send")):
                # Email never goes out from inside the loop; this reply has no room for a Send email card.
                a = dict(p2.get("args") or {})
                item = f" about #{a.get('item_id')}" if a.get("item_id") else ""
                return {"ok": True, "status": "done", "steps": res.ledger.to_dicts(), "sources": res.sources,
                        "message": (f"I drafted the email (not sent):\nSubject: {a.get('subject')}\n\n{a.get('body')}\n\n"
                                    f"To send it, ask me \"email <address>{item}\" and check the Send email card.")}
            if res.status in ("waiting_approval", "waiting_user", "paused_user_input") and res.state is not None:
                self._agent_tasks[res.task_id] = res.state
                if ctx.browser_steps is not None:
                    self._keep_agent_browser(res.task_id, ctx.browser_steps)
                    keep_ctrl = True
                if res.status == "waiting_user":
                    self._waiting_user_task_id = res.task_id
                    self._waiting_since[res.task_id] = self._now()
                elif res.status == "paused_user_input":
                    self._paused_task_id = res.task_id
            out = {
                "ok": res.status in ("done", "waiting_approval", "waiting_user", "paused_user_input"),
                "status": res.status,
                "message": res.answer,
                "steps": res.ledger.to_dicts(),
                "sources": res.sources,
            }
            if getattr(res, "evidence_verified", None) is not None:
                out["evidence_verified"] = res.evidence_verified
            if getattr(res, "evidence_checks", None):
                out["evidence_checks"] = list(res.evidence_checks)
            if getattr(res, "guide_steps", None):
                out["guide_steps"] = list(res.guide_steps)
            if getattr(res, "dry_run_plan", None):
                out["dry_run_plan"] = list(res.dry_run_plan)
            return out
        finally:
            if not keep_ctrl and ctx.browser_steps is not None and hasattr(ctx.browser_steps, "close"):
                ctx.browser_steps.close()

    # -- routing --

    async def parse_intent(self, user_text: str, *, via: str = "chat",
                           recent_context: str = "") -> IntentEnvelope:
        """Route the owner's message, and write one `request_log` row for it (docs/PRIVACY_PROOF_SPEC.md B1).
        The row's id becomes the current request, so what this message changes is linked to the owner's words."""
        self._last_user_text = user_text
        self._route_context = (recent_context or "").strip()[-1200:] or self._recent_context_text()
        offer, self._grade_offer = self._grade_offer, None
        grade_context, self._grade_context = self._grade_context, False
        envelope = await self._route_intent(user_text, grade_context=grade_context, offer=offer)
        self._last_view = (envelope.parsed.model_dump(exclude={"reply_language"})
                           if isinstance(envelope.parsed, _SAVED_VIEWS) else None)
        if isinstance(envelope.parsed, (ShowGradesIntent, RunPortalGoalIntent)):
            self._grade_context = True
        redact = personal_detail.contains_hkid_pattern(user_text)
        try:
            rid = await asyncio.to_thread(self._write_request, via, user_text, envelope.parsed.intent, redact)
            requestlog.CURRENT.set(rid)
        except sqlite3.Error:
            requestlog.CURRENT.set(None)  # a log failure never blocks the owner's request
        return envelope

    def _write_request(self, via: str, text: str, intent: str, redact: bool) -> int:
        conn = connect(self.db_path)
        try:
            return requestlog.write(conn, via, text, intent, now=self._now(), redact=redact)
        finally:
            conn.close()

    async def _route_intent(self, user_text: str, *, grade_context=False, offer=None) -> IntentEnvelope:
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        if not detect_injection(user_text, owner_chat=True):
            if re.fullmatch(
                r"\s*(?:please\s+)?(?:let\s+me\s+edit(?:\s+(?:it|the\s+draft|the\s+email))?"
                r"|edit\s+(?:the\s+|my\s+)?(?:draft|email(?:\s+card)?))\s*[.!?]*\s*",
                user_text or "",
                re.IGNORECASE,
            ):
                return IntentEnvelope(
                    parsed=GeneralHelpIntent(
                        reply_language=lang,
                        clarification_prompt=(
                            "你可以直接喺上面張電郵卡修改收件人、副本、主旨同內文，然後撳「Save edits」。"
                            if lang == "zh-HK"
                            else "You can edit To, Cc, Subject, and Body directly inside the email card above, then click Save edits."
                        ),
                    ),
                    reply_language=lang,
                    confidence=1.0,
                )
            # "why did you skip the IAEE mail?": a short question read by code. It runs before the model router and
            # before the check-message rule (so "why is this mail phishing?" is explained, not re-scanned); a
            # provenance question ("why is the lab due Friday?") has no explain shape and still goes to show_audit.
            explain_req = detect_explain_request(user_text)
            if explain_req is not None:
                return IntentEnvelope(parsed=explain_req, reply_language=explain_req.reply_language, confidence=1.0)
            # "you should have kept it" / "this is spam": a correction is built here from the owner's own words and
            # never from model output (the model's intent list has no correction, and one that appears is dropped).
            for detector in (detect_lesson_request, detect_correction):
                found = detector(user_text)
                if found is not None:
                    return IntentEnvelope(parsed=found, reply_language=found.reply_language, confidence=1.0)
            if detect_setup_request(user_text):
                return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_SETUP_HELP[lang]),
                                      reply_language=lang, confidence=1.0)
        check = detect_check_message_request(user_text)  # first: a pasted phish may hold injection text, and code reads it
        if check is not None:
            return IntentEnvelope(parsed=check, reply_language=check.reply_language, confidence=1.0)
        if detect_injection(user_text, owner_chat=True):
            # Not a T3 request: the owner may have pasted a poisoned email. Do nothing with it.
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_INJECTION_REPLY),
                                  reply_language=lang, confidence=1.0)
        undo_req = detect_undo_request(user_text)  # "undo that": the owner's own words, never the model's
        if undo_req is not None:
            return IntentEnvelope(parsed=undo_req, reply_language=lang, confidence=1.0)
        watch_list = detect_watch_list(user_text)  # "what are you watching" / "stop watching #3"
        if watch_list is not None:
            return IntentEnvelope(parsed=watch_list.model_copy(update={"reply_language": lang}), reply_language=lang,
                                  confidence=1.0)
        watch_parts = detect_watch_request(user_text)  # "watch eStudent for a seat in COMP1011 every 30 minutes"
        if watch_parts is not None:
            watch_intent = await asyncio.to_thread(self._resolve_watch, watch_parts, lang)
            if watch_intent is not None:
                return IntentEnvelope(parsed=watch_intent, reply_language=lang, confidence=1.0)
        reminder = detect_reminder_request(user_text)  # "remind me to ... on ...": the owner's own deadline
        if reminder is not None:
            return IntentEnvelope(parsed=reminder, reply_language=reminder.reply_language, confidence=1.0)
        accuracy = detect_mail_accuracy_request(user_text)  # "how accurate is mail sorting on my real mail?"
        if accuracy is not None:
            return IntentEnvelope(parsed=accuracy, reply_language=accuracy.reply_language, confidence=1.0)
        archive = detect_archive_request(user_text)  # "archive #12": a card first; never the model's choice
        if archive is not None:
            problem = await asyncio.to_thread(self._archive_problem, archive)
            if problem is not None:
                return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=archive.reply_language,
                                                               clarification_prompt=problem),
                                      reply_language=archive.reply_language, confidence=1.0)
            return IntentEnvelope(parsed=archive, reply_language=archive.reply_language, confidence=1.0)
        contact = detect_save_contact(user_text)  # owner's own command; never model-built
        if contact is not None:
            return IntentEnvelope(parsed=contact, reply_language=lang, confidence=1.0)
        discord_detail = detect_discord_detail(user_text)  # "discord minimal": the owner's own words
        if discord_detail is not None:
            return IntentEnvelope(parsed=discord_detail, reply_language=lang, confidence=1.0)
        detail = detect_personal_detail_statement(user_text)  # "my HKID is ...": saved by code, never routed
        if detail is not None:
            return IntentEnvelope(parsed=detail, reply_language=lang, confidence=1.0)
        if personal_detail.contains_hkid_pattern(user_text):
            # An ID number the owner did not label as a save command must not reach the model
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_ID_LOOKS_LIKE),
                                  reply_language=lang, confidence=1.0)
        study = detect_study_command(user_text)  # owner's own words; hours and times never model-built
        if study is not None:
            return IntentEnvelope(parsed=study, reply_language=lang, confidence=1.0)
        choice = detect_resolve_conflict(user_text)  # "use the email date": the owner's words, never the model's
        if choice is not None:
            return IntentEnvelope(parsed=choice, reply_language=lang, confidence=1.0)
        guide = detect_settings_guide(user_text)  # "how do I turn on email sending?": the Settings section, a button
        if guide is not None:
            return IntentEnvelope(parsed=guide, reply_language=guide.reply_language, confidence=1.0)
        sites = await asyncio.to_thread(self._chat_sites)
        site_names = [s.name for s in sites]
        from secretary.chat.open_sites import parse as parse_open

        last_open, self._last_open = self._last_open, ()
        courses = tuple(s.name for s in sites if s.enabled and s.kind in ("canvas", "blackboard", "moodle", "brightspace"))
        direct = parse_open(user_text, site_names, last_open, courses)
        if direct:
            return IntentEnvelope(parsed=direct, reply_language=lang, confidence=1.0)
        # With the model running, grades / settings / logs / site lists are ordinary chat. A settings or site
        # change still has to be read from the owner's own words, because it ends on a signed card.
        admin = (detect_admin_change(user_text, site_names) if self._model_ready()
                 else detect_admin_request(user_text, site_names))
        if admin is not None:
            if isinstance(admin, AddSiteIntent) and admin.preset == TAB_PRESET:
                admin = await asyncio.to_thread(self._tab_add, admin, lang)  # the page open in Agent Chrome: a card
            if (isinstance(admin, AddSiteIntent) and admin.url and not admin.preset and not admin.hosts
                    and await asyncio.to_thread(self._typed_add_ok, admin, user_text)):
                # the owner typed the exact address and nothing else would be opened: no card (site_admin.py)
                admin = AddTypedSiteIntent(name=admin.name, url=admin.url)
            if isinstance(admin, ADMIN_CARD_INTENTS):
                problem = await asyncio.to_thread(self._admin_problem, admin)
                if problem is not None:  # refused before any card: say why, sign nothing
                    admin = GeneralHelpIntent(reply_language=lang, clarification_prompt=problem[:280])
            return IntentEnvelope(parsed=admin, reply_language=lang, confidence=1.0)
        forget = detect_forget_request(user_text)  # a delete is asked for in the owner's own words, never the model's
        if forget is not None:
            return IntentEnvelope(parsed=forget, reply_language=lang, confidence=1.0)
        ask_notes = detect_ask_notes(user_text)  # "in my notes ...": answered from the local index, never mail
        if ask_notes is not None:
            return IntentEnvelope(parsed=ask_notes, reply_language=lang, confidence=1.0)
        # Bare "done" / "cancel" while a sign-in card is waiting skips the model.
        # Full phrases ("lemme sign in", "I want to log into Outlook") go to the local LLM when online.
        signin = detect_signin_handback(user_text)
        pending = self.pending_signin()
        # Accept only an immediately preceding, server-created read offer. Never infer consent from history.
        if self._recent_turns and re.fullmatch(
            r"(?:yes(?: please)?|ok(?:ay)?|sure|好呀?|係)[.!！。]?", user_text.strip(), re.I
        ):
            previous = self._recent_turns[-1][1]
            if pending and pending.kind == "browser" and previous == signin_text(pending):
                return IntentEnvelope(parsed=SignInHandbackIntent(action="open", reply_language=lang),
                                      reply_language=lang, confidence=1.0)
            if offer and previous == offer[1] and self._now() < offer[0]:
                read = RunPortalGoalIntent(url=offer[2], goal="Read my current grades and assessment scores",
                                           reply_language=lang)
                return IntentEnvelope(parsed=read, reply_language=lang, confidence=1.0)
        if signin is not None and signin.bare and self.pending_signin() is not None:
            return IntentEnvelope(parsed=signin, reply_language=signin.reply_language, confidence=1.0)
        if signin is not None and not signin.bare and (
                self.llm is None or (callable(getattr(self.llm, "offline", None)) and self.llm.offline())):
            return IntentEnvelope(parsed=signin, reply_language=signin.reply_language, confidence=1.0)
        browser_step = detect_browser_step_request(user_text)  # shows a card; nothing runs without approval
        if browser_step is not None:
            return IntentEnvelope(parsed=browser_step, reply_language=browser_step.reply_language, confidence=1.0)
        portal_goal = detect_portal_goal(user_text)  # pasted URL + goal on allowed_hosts only
        if portal_goal is not None:
            return IntentEnvelope(parsed=portal_goal, reply_language=portal_goal.reply_language, confidence=1.0)
        if not self._model_ready():
            if _TIMETABLE_ASK_RE.search(user_text) and not _TIMETABLE_NOT_RE.search(user_text) and len(user_text) <= 160:
                # "show my timetable" / "我嘅課表": read it from eStudent when the model is off.
                tt = await asyncio.to_thread(self._named_site_goal, f"open eStudent and {user_text.strip()}", lang)
                if tt is not None:
                    return IntentEnvelope(parsed=tt, reply_language=lang, confidence=1.0)
            named = await asyncio.to_thread(self._named_site_goal, user_text, lang)  # "open eStudent and ..."
            if named is not None:
                return IntentEnvelope(parsed=named, reply_language=lang, confidence=1.0)
        envelope = await self._route(user_text)
        if isinstance(envelope.parsed, ADMIN_CHANGE_INTENTS):
            # a settings or site change the code did not read from the owner's own words: never staged
            envelope = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=MODEL_CHANGE_REFUSAL),
                                      reply_language=lang, confidence=1.0)
        elif isinstance(envelope.parsed, (CorrectionIntent, ForgetLessonIntent, ShowLessonsIntent)):
            envelope = _heuristic_route(user_text)  # only the owner's own words may correct or forget
        if isinstance(envelope.parsed, ResolveConflictIntent):
            envelope = _heuristic_route(user_text)  # a state change the owner's own words did not ask for
        if _off_topic_route(envelope.parsed, user_text):
            # The small router model sometimes jumps to an unrelated card ("open <Blackboard> and list my courses" ->
            # portfolio; "I'm interested in AI ..." -> an opportunity; English deadlines -> timeline; study plan -> routine).
            envelope = _heuristic_route(user_text)
        if (isinstance(envelope.parsed, ProhibitedT3Intent)
                and envelope.parsed.attempted_action == "portal_submission"
                and _LOGIN_WORD_RE.search(user_text)):
            envelope = IntentEnvelope(
                parsed=ProhibitedT3Intent(
                    attempted_action="credential_login",
                    safe_t2_alternative=_T3_DEFAULT_ALTERNATIVES["credential_login"],
                ),
                reply_language=lang,
                confidence=envelope.confidence,
            )
        if isinstance(envelope.parsed, UpdateProfileIntent):
            envelope = self._vet_profile_edit(envelope, user_text)
        if detect_send_request(user_text) and not isinstance(envelope.parsed, SendEmailIntent):
            # A clear "email X ..." request stays a send request whatever the model said; keep the
            # model's item pointer if it found one.
            p = envelope.parsed
            id_m = _NUM_ID_RE.search(user_text)
            envelope = IntentEnvelope(parsed=SendEmailIntent(
                item_id=getattr(p, "item_id", None) or (id_m.group(1) if id_m else None),
                title_hint=getattr(p, "title_hint", None) or _send_hint(user_text) or None,
                question=user_text[:400]), reply_language=lang, confidence=envelope.confidence)
        if self._model_ready():
            envelope = await self._live_site_after_model(envelope, user_text, lang, grade_context=grade_context)
        return envelope

    def _explains_something(self, intent: ExplainDecisionIntent) -> bool:
        """The question names a message (found or not), or "that one" still points at one."""
        if intent.item_id or _NAMELESS_RE.sub("", intent.title_hint or "").strip():
            return True
        conn = connect(self.db_path)
        try:
            return bool(explain.find_candidates(conn, intent.title_hint, intent.item_id, aspect=intent.aspect))
        finally:
            conn.close()

    def _audits_something(self, intent: ShowAuditIntent) -> bool:
        conn = connect(self.db_path)
        try:
            return self._lead_item(conn, intent.title_hint) is not None
        finally:
            conn.close()

    def _view_shown(self, parsed: Any) -> bool:
        """The previous message was already answered with this very list."""
        return self._last_view is not None and self._last_view == parsed.model_dump(exclude={"reply_language"})

    async def _live_site_after_model(self, envelope: IntentEnvelope, user_text: str,
                                     lang: str, *, grade_context: bool = False) -> IntentEnvelope:
        """A named course-site read the model left as help, or mistook for stored grades or the timeline."""
        parsed = envelope.parsed
        if isinstance(parsed, (ProhibitedT3Intent, SendEmailIntent, RunPortalGoalIntent)):
            return envelope
        timetable = (_TIMETABLE_ASK_RE.search(user_text) and not _TIMETABLE_NOT_RE.search(user_text)
                     and len(user_text) <= 160)
        if timetable:
            tt = await asyncio.to_thread(self._named_site_goal, f"open eStudent and {user_text.strip()}", lang)
            if tt is not None:
                return IntentEnvelope(parsed=tt, reply_language=lang, confidence=envelope.confidence)
        named = await asyncio.to_thread(self._named_site_goal, user_text, lang)
        if named is not None:
            return IntentEnvelope(parsed=named, reply_language=lang, confidence=1.0)
        help_ = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)
        if isinstance(parsed, ExplainDecisionIntent) and not await asyncio.to_thread(self._explains_something, parsed):
            return help_  # "why" about the last answer, not about one stored message
        if (isinstance(parsed, ShowAuditIntent) and not parsed.item_id and self._route_context
                and not await asyncio.to_thread(self._audits_something, parsed)):
            return help_  # "do they agree?": about the items just talked about, not one the log can be asked for
        if isinstance(parsed, SearchMemoryIntent) and _is_nameless_why_search(user_text, parsed.query):
            return help_  # "For anything you find, show me why." is not a literal text search in memory
        if isinstance(parsed, _SAVED_VIEWS) and _LOOK_AROUND_RE.search(user_text) and not _LOCAL_DATA_RE.search(user_text):
            return help_  # a saved list alone cannot look around the live sites
        if isinstance(parsed, ShowDigestIntent) and _SKIPPED_OR_WAITING_RE.search(user_text):
            return help_  # the saved digest does not know what was skipped or what is waiting on the owner
        if isinstance(parsed, ShowDigestIntent) and _TODAY_ONLY_RE.search(user_text) and not _TODAY_BROAD_RE.search(user_text):
            return IntentEnvelope(parsed=ReadDeadlinesIntent(window_days=1),
                                  reply_language=lang, confidence=envelope.confidence)
        if isinstance(parsed, _SAVED_VIEWS) and self._view_shown(parsed) and self._recent_turns \
                and " ".join(user_text.casefold().split()) != " ".join(self._recent_turns[-1][0].casefold().split()):
            return help_  # the same list again cannot be what other words asked for ("go further", "is that all?")
        if isinstance(parsed, _SAVED_VIEWS) and not _LOCAL_DATA_RE.search(user_text):
            # A saved list cannot say what a site shows: when the owner names one of their own sites, look there.
            sites = await asyncio.to_thread(self._chat_sites)
            if any(s.enabled and _names_site(user_text, s.name) for s in sites):
                return help_
        if isinstance(parsed, ShowGradesIntent) or (
            isinstance(parsed, GeneralHelpIntent) and grade_context and self._route_context and envelope.confidence < 1
            and not self._waiting_user_task_id
        ):
            reply = await asyncio.to_thread(self._grade_followup, user_text, self._route_context, lang)
            if reply:
                self._grade_context = True
                return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=reply),
                                      reply_language=lang, confidence=1.0)
        return envelope

    def _grade_followup(self, question: str, history: str, lang: str) -> str | None:
        from secretary.chat import grade_focus

        conn = connect(self.db_path)
        try:
            rows = repo.list_grades(conn)
            sites = [s for s in repo.list_sites(conn, enabled_only=True)
                     if s.kind in ("canvas", "blackboard", "moodle", "brightspace")]
        finally:
            conn.close()
        if not rows and not history:
            return None
        pick = grade_focus.select(self.llm, question, history, rows)
        if not pick or pick.view in ("overview", "unrelated"):
            return None
        zh = lang == "zh-HK"
        row = rows[pick.row - 1] if pick.row else None
        if pick.view == "live":
            if not sites:
                return ("請先喺 Sites 加入課程網站，先可以查最新分數。" if zh else
                        "I need a course site to check live marks. Add one in Sites first.")
            name = messages.esc(sites[0].name)[:80]
            prompt = (f"要我去 {name} 查最新分數嗎？" if zh else
                      f"Should I check {name} for your latest marks?")
            self._grade_offer = (self._now() + timedelta(minutes=5), prompt, sites[0].start_url)
            return prompt
        if pick.view == "latest":
            row = grade_focus.latest(rows, row)
            if row is None:
                return ("未有評分日期，分唔到邊份最新。" if zh else
                        "I don't have a dated assessment for that. I can't tell which mark came back last.")
        if pick.view == "unclear" or row is None:
            if pick.view == "pass":
                return ("邊科或邊份功課？我仲需要合格分數先可以判斷。" if zh else
                        "Which course or assessment do you mean? I also need the pass mark to tell whether you passed.")
            return ("未能確定你指邊個分數。係邊科或邊份功課？" if zh else
                    "I couldn't pin that down to one stored mark. Which course or assessment do you mean?")
        label = messages.esc(row["title"])[:55] if row["assignment_id"] else ("目前總分" if zh else "current total")
        result = f"{messages.esc(row['course_name'])[:60]} — {label}: {_score(row)}"
        if pick.view == "pass":
            result += ("\n我冇合格標準。合格分數係幾多？" if zh else
                       "\nI don't have the pass criteria. What's the pass mark?")
        if pick.view == "latest":
            result += f" ({row['graded_at'][:10]})"
        return result[:280]

    @staticmethod
    def _vet_profile_edit(envelope: IntentEnvelope, user_text: str) -> IntentEnvelope:
        """Keep a profile edit only if every field is allowed and every value is in the owner's own
        words; otherwise answer with a fixed sentence and write nothing."""
        p = envelope.parsed
        assert isinstance(p, UpdateProfileIntent)
        try:
            raw = [profile_edit.Edit(p.field, p.value, p.add), *(profile_edit.Edit(e.field, e.value, e.add) for e in p.more)]
            done = [profile_edit.normalize(e, user_text, email_ok=is_plain_address) for e in raw[:profile_edit.MAX_EDITS]]
        except profile_edit.ProfileEditError as exc:
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=envelope.reply_language,
                                                           clarification_prompt=str(exc)),
                                  reply_language=envelope.reply_language, confidence=1.0)
        first, rest = done[0], done[1:]
        return IntentEnvelope(
            parsed=UpdateProfileIntent(field=first.field, value=first.value, add=first.add,
                                       more=[ProfileEdit(field=e.field, value=e.value, add=e.add) for e in rest]),
            reply_language=envelope.reply_language, confidence=envelope.confidence)

    async def _route(self, user_text: str) -> IntentEnvelope:
        if self.llm is None:
            return _heuristic_route(user_text)

        guarded_sys, canary = inject_canary(build_intent_router_system_prompt(self._now().date().isoformat()))
        try:
            router_user = user_text
            hist = (self._route_context or "").strip()
            if hist:
                from secretary.safety.untrusted import wrap_untrusted

                router_user = ("Recent conversation (context only):\n" + wrap_untrusted(hist[-1200:], "chat:history")
                               + "\nCurrent user request: " + user_text)
            flat = await asyncio.to_thread(
                self.llm.complete_json, system=guarded_sys, user=router_user, schema=FlatIntentCall,
                step="chat_intent_route", private=True, max_tokens=400)
            if detect_canary_leak(flat.model_dump_json(), canary):
                return _heuristic_route(user_text)
            envelope = flat.to_envelope(user_text)
        except Exception as exc:  # model down, bad JSON, out-of-range field, PrivacyError: keyword router
            envelope = _heuristic_route(user_text)
            from secretary.llm.client import model_unreachable

            if model_unreachable(exc):
                envelope = await asyncio.to_thread(self._model_down_help, envelope, user_text)
            return envelope
        # The reply language follows the owner's own words (Chinese characters or not), never the model's guess:
        # an English "Hi" was answered in Chinese on Bosco's Dec 20 run.
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        if envelope.reply_language != lang:
            parsed = envelope.parsed
            if "reply_language" in getattr(type(parsed), "model_fields", {}):
                parsed = parsed.model_copy(update={"reply_language": lang})
            envelope = IntentEnvelope(parsed=parsed, reply_language=lang, confidence=envelope.confidence)
        if isinstance(envelope.parsed, GeneralHelpIntent) and not detect_send_request(user_text):
            # Not a request: answer like a chatbot (checked text only, no data, no actions). A reply in the other
            # language is refused by chat_reply, and the fixed greeting in the owner's language is used instead.
            reply = await asyncio.to_thread(
                chat_reply, self.llm, user_text, lang, self._route_context) or greeting_reply(user_text, lang)
            if reply:
                envelope = IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=reply),
                    reply_language=lang, confidence=envelope.confidence)
            elif bool(_ZH_RE.search(envelope.parsed.clarification_prompt or "")) != (lang == "zh-HK"):
                envelope = _heuristic_route(user_text)  # the model's help text is in the other language
        return envelope

    def _never_set_up(self) -> bool:
        """No model files on this PC and none ever answered here: a new user, not a model that stopped."""
        from secretary.llm import server as model_server

        if not model_server.missing(self.settings, experts=False):
            return False
        conn = connect(self.db_path)
        try:
            return conn.execute("SELECT 1 FROM run_log WHERE error IS NULL LIMIT 1").fetchone() is None
        finally:
            conn.close()

    def _model_down_help(self, envelope: IntentEnvelope, user_text: str) -> IntentEnvelope:
        """The model did not answer and the keyword router found no task: say the model stopped (and why, when its
        log shows it) instead of the general help text, so the owner knows to restart it."""
        p = envelope.parsed
        default = GeneralHelpIntent.model_fields["clarification_prompt"].default
        if not isinstance(p, GeneralHelpIntent) or (p.clarification_prompt or default) != default:
            return envelope
        zh = bool(_ZH_RE.search(user_text))
        reason = None
        try:
            from secretary.llm import server as model_server

            reason = model_server.crash_reason(self.settings)
        except Exception:  # noqa: BLE001 - the message works without a reason
            reason = None
        if reason is None and self._never_set_up():
            lang0: Literal["en", "zh-HK"] = "zh-HK" if zh else "en"
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang0, clarification_prompt=_NO_AI_YET[lang0]),
                                  reply_language=lang0, confidence=envelope.confidence)
        if zh:
            msg = ("本機模型停咗" + ("（log 有錯誤）" if reason else "") + "，暫時只靠關鍵字理解你，搵唔到對應嘅工作。"
                   "去 Settings → Model 撳 Restart；或者講網址、項目編號，或「截止日期」。")
        else:
            msg = ("The local model stopped" + (f": {reason}" if reason else " answering") +
                   ". I can only use keywords now and found no task in your words. Restart it in Settings → Model, "
                   "or ask with a site address or an item number.")[:280]
        lang: Literal["en", "zh-HK"] = "zh-HK" if zh else "en"
        return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=msg),
                              reply_language=lang, confidence=envelope.confidence)

    @staticmethod
    def _check_message(conn: sqlite3.Connection, intent: CheckMessageIntent) -> str:
        """'Is this email safe?' Rules only (safety/phishing.py): pasted text or a stored message is scanned by
        code, nothing is sent to the model, no link is opened. Host names are shown defanged."""
        lang = intent.reply_language
        zh = lang == "zh-HK"
        if intent.text:
            sender, subject, body, meta = phishing.parse_pasted(intent.text)
            return phishing.chat_text(phishing.assess_message(sender, subject, body, meta), lang)
        raw = str(intent.item_id or "").strip().lstrip("#")
        if not raw.isdigit():
            from secretary.agent_loop.tools import flagged_lines

            flagged = "\n".join(flagged_lines(conn)[:6])  # "anything fishy?" names no message: the ones already marked are the answer
            head = (("已標記為可疑嘅訊息（唔好跟佢哋講嘅做）：\n" if zh else "Marked as suspicious (do not follow what they ask):\n")
                    + flagged + "\n\n" + ("想查另一封：" if zh else "To check another one: ")) if flagged else ""
            return head + ("請貼上封電郵嘅內容（最好連埋寄件人同主旨），或者話我知電郵項目嘅 #號碼，例如「check email #12」。"
                    if zh else
                    "Paste the email text under your question (with the From and Subject lines if you can), or give "
                    "me the #number of one of its items, for example \"check email #12\".")
        row = conn.execute("SELECT raw_item_id FROM item WHERE id = ?", (int(raw),)).fetchone()
        mail = repo.raw_item_mail(conn, int(row["raw_item_id"])) if row else None
        if mail is None:
            return f"我搵唔到項目 #{raw}。" if zh else f"I cannot find item #{raw}."
        if mail["kind"] not in MAIL_KINDS:
            return (f"#{raw} 唔係來自電郵，所以我冇喺度檢查。" if zh else
                    f"Item #{raw} did not come from an email, so I did not check it here.")
        rid = int(mail["id"])
        warnings = phishing.check_row(mail_warn.sender_of(mail["name"]), mail["title"], mail["body_text"],
                                      mail["meta_json"])
        head = f"#{raw} 「{messages.esc(mail['title'])[:80]}」" if zh else f"Email #{raw} \"{messages.esc(mail['title'])[:80]}\""
        lines = [head, phishing.chat_text(warnings, lang)]
        if mail["meta_json"] is None:
            lines.append("呢封係舊郵件，冇儲存連結資料，我只可以睇內容文字。" if zh else
                         "This email was collected before link checking existed, so I could only read its text, not its links.")
        if repo.mail_warning_rows(conn, rid, include_dismissed=True) and not repo.mail_warning_rows(conn, rid):
            lines.append("你之前已經標記呢封「冇問題」。" if zh else "You marked this email as fine earlier.")
        return "\n".join(lines)

    # -- T2 target binding (called by the AG-UI router before signing) --

    async def resolve_t2_target(self, intent: IntentUnion) -> str | None:
        return await asyncio.to_thread(self._resolve_t2_sync, intent)

    async def clarify_t2_target(
        self,
        intent: IntentUnion,
        user_text: str = "",
        recent_context: str = "",
    ) -> str | None:
        return await asyncio.to_thread(self._clarify_t2_sync, intent, user_text, recent_context)

    def _clarify_t2_sync(self, intent: IntentUnion, user_text: str, recent_context: str) -> str | None:
        if not isinstance(intent, ExportCalendarIntent):
            return None
        from secretary.agent_loop.read_only import wants_preview_first
        from secretary.agent_loop.tools import _format_due_local

        plural_or_preview = wants_preview_first(user_text) or bool(
            re.search(r"\b(?:ones|them|those|these|all|confirmed|items|deadlines|events|obligations)\b", user_text or "", re.I)
        )
        if not plural_or_preview:
            return None
        tz = self.settings.tz
        now = self._now()
        ctx_text = "\n".join([recent_context or "", *(a for _, a in self._recent_turns)])
        mentioned_ids = list(dict.fromkeys(int(m) for m in re.findall(r"#(\d+)", ctx_text)))
        conn = connect(self.db_path)
        try:
            # every saved item still ahead, plus the ones talked about by number; never one whose day has passed
            rows: list[sqlite3.Row] = list(repo.items_due_between(conn, now, now + timedelta(days=14)))
            if mentioned_ids:
                marks = ",".join("?" for _ in mentioned_ids)
                fetched = conn.execute(
                    f"SELECT id, type, title, course, due_at, time_known, status, suspicious FROM item "
                    f"WHERE id IN ({marks}) AND status NOT IN ('dismissed', 'superseded') AND suspicious = 0",
                    mentioned_ids,
                ).fetchall()
                today = repo.utc_iso(now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0))
                have = {int(r["id"]) for r in rows}
                rows += [r for r in fetched if int(r["id"]) not in have and r["due_at"] and r["due_at"] >= today]
            rows = messages.dedupe_reminder_clones(conn, rows, tz=tz, check_all_saved=True)
            rows = sorted(rows, key=lambda r: (r["due_at"], r["id"]))
            more, rows = max(0, len(rows) - CALENDAR_LIST_MAX), rows[:CALENDAR_LIST_MAX]
        finally:
            conn.close()
        if not rows:
            return None
        lines: list[str] = []
        for r in rows:
            course = f" [{r['course']}]" if r["course"] else ""
            tk = r["time_known"] if "time_known" in r.keys() else 1
            due = _format_due_local(r["due_at"], tk, tz)
            lines.append(f"- #{r['id']} ({r['type']}){course} {r['title']} — {due}")
        reply = (
            "Nothing has been written or staged yet. Calendar export stages one item at a time on an approval card.\n\n"
            "Confirmed saved items you can preview for your calendar:\n"
            + "\n".join(lines)
            + (f"\n(and {more} later ones)" if more else "")
            + "\n\nWhich one should I preview on a calendar approval card? Reply with its #number, course code, or exact title."
        )
        self._remember_turn(user_text, reply)
        self._note_session_waiting("Choose one confirmed saved item to preview for calendar export.")
        return reply

    def _resolve_t2_sync(self, intent: IntentUnion) -> str | None:
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ExportStudyPlanIntent):
                pid = intent.plan_id or study_flow.latest_proposed_plan_id(conn, now=self._now())
                plan = repo.get_study_plan(conn, pid) if pid else None
                return str(pid) if plan is not None and plan["status"] == "proposed" else None
            if isinstance(intent, ForgetDataIntent):
                plan = self._forget_plan(conn, intent)
                return plan.target() if plan is not None else None
            if isinstance(intent, ADMIN_CARD_INTENTS):
                try:
                    return self._admin_plan(conn, intent)[0]
                except (settings_edit.SettingEditError, SiteError):
                    return None
            if isinstance(intent, ArchiveMailIntent):
                return intent.item_id if self._archive_source(conn, int(intent.item_id)) else None
            if isinstance(intent, WatchSiteIntent):
                if not is_site_url_allowed(intent.url, self._portal_hosts(conn, self._now())):
                    return None
                return "watch-" + hashlib.sha256(
                    f"{intent.url}|{intent.goal}|{intent.every_min}|{intent.days}".encode("utf-8")).hexdigest()[:16]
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
        if isinstance(intent, ForgetDataIntent):
            return await asyncio.to_thread(self._bind_forget, target)
        if isinstance(intent, ADMIN_CARD_INTENTS):
            return await asyncio.to_thread(self._bind_admin, intent, target)
        if isinstance(intent, ArchiveMailIntent):
            return await asyncio.to_thread(self._bind_archive, target)
        if isinstance(intent, WatchSiteIntent):
            return {"url": intent.url, "site_name": intent.site_name, "goal": intent.goal,
                    "every_min": intent.every_min, "days": intent.days}
        if not isinstance(intent, ScoutOpportunityIntent):
            return {}
        return await asyncio.to_thread(self._bind_scout_url, target)

    # -- archive one mail in Gmail (T2): the Inbox label comes off, nothing is deleted --

    def _archive_source(self, conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
        """The mail an item came from, when it came from Gmail and carries its own Message-ID."""
        row = conn.execute("SELECT r.title AS subject, r.meta_json AS meta, s.kind AS kind FROM item i "
                           "JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id "
                           "WHERE i.id = ?", (item_id,)).fetchone()
        if row is None or row["kind"] != "outlook":
            return None
        try:
            meta = json.loads(row["meta"] or "{}") or {}
        except ValueError:
            meta = {}
        mid = meta.get("message_id")
        account = meta.get("account") if isinstance(meta.get("account"), int) else 0
        return ({"subject": str(row["subject"] or "")[:200], "message_id": str(mid), "account": account}
                if mid else None)

    def _archive_problem(self, intent: ArchiveMailIntent) -> str | None:
        zh = intent.reply_language == "zh-HK"
        if not self.settings.gmail_configured:
            return ("未有郵箱。喺 Settings → Mail account 加你嘅 Gmail。" if zh else
                    "No mail account yet. Add your Gmail in Settings -> Mail account first.")
        conn = connect(self.db_path)
        try:
            if conn.execute("SELECT 1 FROM item WHERE id = ?", (int(intent.item_id),)).fetchone() is None:
                return (f"搵唔到 #{intent.item_id}。" if zh else f"There is no item #{intent.item_id}.")
            if self._archive_source(conn, int(intent.item_id)) is None:
                return ("呢項唔係由 Gmail 嚟，或者係加入封存功能之前讀嘅，所以搵唔到嗰封信。" if zh else
                        f"#{intent.item_id} did not come from your Gmail, or it was read before archiving was "
                        "added, so I cannot find that exact mail. Mail collected from now on can be archived.")
        finally:
            conn.close()
        return None

    def _bind_archive(self, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            src = self._archive_source(conn, int(target)) or {}
        finally:
            conn.close()
        return {"message_id": src.get("message_id", ""), "subject": src.get("subject", "")}

    # -- settings and sites by chat (secretary/settings_edit.py, secretary/site_admin.py) --

    def _chat_sites(self) -> list:
        conn = connect(self.db_path)
        try:
            return repo.list_sites(conn)
        except sqlite3.Error:
            return []
        finally:
            conn.close()

    def _admin_plan(self, conn: sqlite3.Connection, intent: IntentUnion) -> tuple[str, dict[str, Any], str]:
        """(target, signed arguments, card text) for one settings or site change. Raises SettingEditError or
        SiteError with an owner-facing sentence. Values come from the owner's words and stored rows only."""
        if isinstance(intent, ChangeSettingIntent):
            planned = settings_edit.plan_change(conn, self.settings, intent.name, intent.value)
            return f"setting:{planned.key}", planned.arguments(), settings_edit.describe_change(planned)
        if isinstance(intent, AddSiteIntent):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.plan_add(conn, name=intent.name, url=intent.url, preset_code=intent.preset,
                                       extra_hosts=intent.hosts)
            return site_admin.add_target(site), site_admin.add_arguments(site), site_admin.describe_add(site)
        if isinstance(intent, (EditSiteIntent, RemoveSiteIntent)):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.find_site(conn, intent.name)
            if site is None:
                raise SiteError(site_admin.unknown_site_text(conn, intent.name))
            if isinstance(intent, RemoveSiteIntent):
                return f"site:{site.id}", site_admin.remove_arguments(site), site_admin.describe_remove(conn, site)
            plan = site_admin.plan_edit(conn, site, _site_changes(site, intent))
            return f"site:{site.id}", plan.arguments(), site_admin.describe_edit(plan)
        if isinstance(intent, (SaveRecipeIntent, DeleteRecipeIntent)):
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.find_site(conn, intent.name)
            if site is None:
                raise SiteError(site_admin.unknown_site_text(conn, intent.name))
            if isinstance(intent, DeleteRecipeIntent):
                if not site.recipe:
                    raise SiteError(f"{site.name} has no taught steps to delete.")
                return (f"site:{site.id}", recipe_admin.delete_arguments(site), recipe_admin.describe_delete(site))
            plan = recipe_admin.plan_save(conn, site, db_key=str(self.db_path), keep=intent.keep, now=self._now(),
                                          extra_danger=danger_words_from(self.settings.portal_danger_words))
            return plan.target, plan.arguments(), recipe_admin.describe_save(site, plan)
        raise SiteError("That is not a settings or site change.")

    def _portal_hosts(self, conn: sqlite3.Connection, now: datetime) -> tuple[str, ...]:
        repo.ensure_default_sites(conn, now=now)
        return tuple(dict.fromkeys(h for s in repo.list_sites(conn) if s.enabled for h in s.allowed_hosts if h))

    def _vision_ready(self) -> bool:
        """Is the screen-reading helper answering on this PC? Asked once per browser run (about a second at most),
        so a helper that is off is skipped with a plain reason instead of a network error."""
        from secretary.llm.client import server_status

        try:
            return bool(server_status(getattr(self.settings, "vision_base_url", "http://127.0.0.1:8092/v1"),
                                      timeout_s=0.25).get("up"))
        except Exception:  # noqa: BLE001
            return False

    def _drive_portal(self, page, surface, goal: str, allowed_hosts: tuple[str, ...], *, max_steps: int = 20,  # noqa: ANN001
                      approved: tuple[Any, ...] = ()):
        """Run the agent loop on this open tab (`agent_loop/site_goal.py`), then add what code can read from the page."""
        from secretary.agent_loop.browser_steps import ComputerUseSession
        from secretary.agent_loop.gate import find_site, site_to_dict
        from secretary.agent_loop.site_goal import run_site_goal

        vision_on = self._vision_ready()
        ctx = self._build_loop_context(goal, session=ComputerUseSession(), browser_steps=surface)
        if not vision_on:
            ctx.point_fn = None
        conn = connect(self.db_path)
        try:
            ctx.session.current_site = find_site([site_to_dict(x) for x in repo.list_sites(conn)], "",
                                                 str(getattr(page, "url", "") or ""))
        finally:
            conn.close()
        res = run_site_goal(goal, surface=surface, allowed_hosts=allowed_hosts, ctx=ctx, max_steps=max_steps,
                            approved=approved)
        resumed = int(getattr(surface, "sso_resumed", 0) or 0)
        if resumed:
            # the agent pressed PolyU's password-less Login itself (Settings switch on): kept in the activity log
            try:
                conn = connect(self.db_path)
                try:
                    repo.audit(conn, "agent", "polyu_sso_resumed",
                               {"site": ", ".join(allowed_hosts[:2]), "count": resumed,
                                "password_page": bool(surface.signin_seen)}, now=self._now())
                finally:
                    conn.close()
            except Exception:  # noqa: BLE001 - the read goes on even if the log line cannot be written
                pass
        if surface.signin_seen and res.status not in ("done", "needs_approval"):
            res.status = "signed_out"
        if res.status in ("stuck", "max_steps", "error") and not vision_on:
            res.reason = (res.reason + "; " if res.reason else "") + "vision_off"
        if res.status in ("done", "stuck", "max_steps", "error") and not res.extracted and not res.answer:
            # Nothing was read into a table: look once more at the page it ended on, so the answer can name that
            # page and the subjects listed there (read by code, never pressed).
            try:
                end = surface.observe()
                res.extracted["page_end"] = _page_end_summary(end.title, end.text, goal)
            except Exception:  # noqa: BLE001 - the page went away; the plain answer still stands
                pass
        return _finish_read(res, goal)

    def _start_agent_chrome(self) -> tuple[int, str]:
        import socket
        from secretary import chrome_launcher

        def up(host: str, port: int) -> bool:
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    return True
            except OSError:
                return False

        if not self.allow_network:
            return 1, "Live browser actions are disabled."
        return chrome_launcher.launch(self.settings, tcp_probe=up)

    @contextmanager
    def _agent_browser(self):
        """Retry connection only, never replay an action that already started."""
        with ExitStack() as stack:
            try:
                browser = stack.enter_context(connect_cdp(self.settings.chrome_cdp_url))
            except CDPConnectionError:
                code, _ = self._start_agent_chrome()
                if code:
                    raise
                browser = stack.enter_context(connect_cdp(self.settings.chrome_cdp_url))
            yield browser

    def _open_sites(self, conn: sqlite3.Connection, intent: OpenSitesIntent) -> str:
        from secretary.collectors import cdp

        if not self.allow_network or not self.settings.computer_use_enabled:
            return "Live browser actions are disabled."
        sites = {s.name: s for s in repo.list_sites(conn, enabled_only=True)}
        targets = {name: sites[name].start_url for name in intent.names if name in sites
                   and is_site_url_allowed(sites[name].start_url, sites[name].allowed_hosts)}
        zh = intent.reply_language == "zh-HK"
        if not targets:
            return "未有可用嘅網站。" if zh else "None of those sites is enabled with an allowed start address."
        self._last_open = tuple(targets)
        urls = list(targets.values())
        try:
            try:
                states = cdp.open_site_tabs(self.settings.chrome_cdp_url, urls)
            except CDPConnectionError:
                code, msg = self._start_agent_chrome()
                if code:
                    return msg
                states = cdp.open_site_tabs(self.settings.chrome_cdp_url, urls)
        except CDPConnectionError:
            return "連唔到 Agent Chrome。" if zh else "I couldn't reach Agent Chrome after trying to start it."
        results = dict(zip(targets, states))
        labels = ({"existing": "已開啟", "opened": "已開新分頁", "failed": "未能打開"} if zh else
                  {"existing": "already open", "opened": "opened in a new tab", "failed": "couldn't open"})
        return "\n".join(f"{name}: {labels[results.get(name, 'failed')]}" for name in intent.names)

    def _run_portal_goal(self, conn: sqlite3.Connection, intent: RunPortalGoalIntent,
                         now: datetime) -> tuple[str, dict[str, Any] | None]:
        text, offer, _signin = self._run_portal_goal_full(conn, intent, now)
        return text, offer

    def _run_portal_goal_full(self, conn: sqlite3.Connection, intent: RunPortalGoalIntent, now: datetime
                              ) -> tuple[str, dict[str, Any] | None, PendingSignIn | None]:
        """Run the agent loop in a new Agent Chrome tab for a pasted URL
        inside configured `allowed_hosts`. T0 auto, T2 pauses with a signed approval card, T3 stays blocked.
        Returns the reply and, when a step waits for the owner, the card offer for that exact step."""
        zh = intent.reply_language == "zh-HK"
        if not self.allow_network:
            return ("公開 sandbox 唔開瀏覽器操作。" if zh else
                    "Live browser actions are off in the public sandbox."), None, None
        target_url = normalize_url(intent.url)
        if not target_url:
            return ("呢條連結格式唔啱，未有打開。" if zh else "That URL is not valid, so I did not open it."), None, None
        allowed_hosts = self._portal_hosts(conn, now)
        if not is_site_url_allowed(target_url, allowed_hosts):
            return (
                f"呢個網址唔喺你設定嘅 allowed_hosts 入面：{target_url}。請先喺 Sites 加入呢個網站先再試。"
                if zh else
                f"That URL is not in your configured allowed_hosts: {target_url}. Add the site in Sites first."
            ), None, None
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        connected = False
        try:
            with self._agent_browser() as browser:
                connected = True
                ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                from secretary.collectors import cdp as cdp_mod

                existing = cdp_mod.find_signed_in_tab(ctx, (read_url(target_url)[1],))
                reused = existing is not None
                page = existing if reused else ctx.new_page()
                surface = None
                res = None
                last_url = None
                try:
                    # The guard (no form posts, no off-site moves) is on before the first page loads.
                    surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed_hosts, extra_danger=extra_danger,
                                                    sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                    surface.goto(target_url)
                    res = self._drive_portal(page, surface, intent.goal, allowed_hosts)
                    last_url = str(getattr(page, "url", "") or "") or None
                finally:
                    detach = getattr(surface, "detach", None) if surface is not None else None
                    if callable(detach):
                        detach()
                    # Keep the tab open when reused or when the owner has something to do in it.
                    if (not reused) and (res is None or res.status not in ("signed_out", "needs_approval", "blocked")):
                        try:
                            page.close()
                        except Exception:
                            pass
        except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused / timeout
            if isinstance(exc, CDPConnectionError) and not connected:
                pending = self._remember_signin(conn, target_url, now=now, goal=intent.goal,
                                                signin_url=None, zh=zh, kind="browser")
                return "", None, pending
            if connected:
                return ("Agent Chrome 已連線，但未能讀取網站。請檢查網頁再試。" if zh else
                        "Agent Chrome connected, but I couldn't read the site. Check the page and try again."), None, None
            return (
                f"連唔到 Agent Chrome 或執行失敗（{type(exc).__name__}）。請先開 Agent Chrome（port 9333）再試。"
                if zh else
                f"Could not run on Agent Chrome ({type(exc).__name__}). Start it in Settings -> Agent Chrome "
                "(or say \"open sign in\") and try again."
            ), None, None
        offer = self._remember_browser_step(res, intent.goal, allowed_hosts, zh=zh, now=now)
        signin = None
        if res.status == "signed_out":
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh)
        elif res.status == "blocked" and _AUTH_BLOCK_RE.search(res.reason or ""):
            # the blocked control was a sign-in (a Login button next to a password box): the owner signs in
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh)
        elif res.status == "blocked":  # a T3 step (confirm, pay, drop, withdraw): the owner may do it by hand
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh,
                                           kind="your_step", step=_t3_step_words(res.reason, zh=zh))
        return _portal_reply(res, zh=zh, card=offer is not None), offer, signin

    # -- the sign-in hand-off: the agent pauses, the owner signs in by hand in Agent Chrome, then says "done" --

    def _site_for(self, conn: sqlite3.Connection, url: str | None = None, name: str | None = None, *,
                  now: datetime):  # noqa: ANN202
        repo.ensure_default_sites(conn, now=now)
        sites = [x for x in repo.list_sites(conn) if x.enabled]
        if name:
            found = site_admin.find_site(conn, name)
            return found if found is not None and found.enabled else None
        host = (read_url(url or "")[1] or "").lower()
        from secretary.collectors.cdp import host_matches

        return next((x for x in sites if any(host_matches(host, h) for h in x.allowed_hosts if h)), None)

    def _remember_signin(self, conn: sqlite3.Connection, url: str | None, *, now: datetime, goal: str | None,
                         signin_url: str | None, zh: bool, site=None, kind: str = "sign_in",  # noqa: ANN001
                         step: str = "") -> PendingSignIn:
        site = site or self._site_for(conn, url, now=now)
        host = (read_url(url or "")[1] or "").lower()
        p = PendingSignIn(
            id=secrets.token_hex(6), site_name=site.name if site else (host or "this site"),
            start_url=site.start_url if site else (url or ""),
            signin_url=signin_url if signin_url and signin_url.startswith("https://") else None,
            site_hosts=tuple(site.allowed_hosts) if site else ((host,) if host else ()),
            signin_hosts=tuple(site.signin_hosts) if site else (), goal=goal, target_url=url, zh=zh,
            created=self._now(), kind=kind, step=step)
        self._signins.clear()  # one hand-off at a time: the newest replaces any older one
        self._signins[p.id] = p
        return p

    def pending_signin(self, sid: str | None = None) -> PendingSignIn | None:
        now = self._now()
        for k in [k for k, v in self._signins.items() if (now - v.created).total_seconds() > SIGNIN_TTL_S]:
            self._signins.pop(k, None)
        if sid is not None:
            return self._signins.get(sid)
        return max(self._signins.values(), key=lambda v: v.created) if self._signins else None

    def open_signin(self, sid: str | None = None) -> dict[str, Any]:
        """Bring the sign-in page up in Agent Chrome (start Agent Chrome first if it is closed). Opens only the
        site's own sign-in tab or start page; never types, never clicks."""
        p = self.pending_signin(sid)
        if p is None:
            return {"ok": False, "message": "That sign-in card has expired. Ask me again and I make a new one."}
        if not self.allow_network:
            return {"ok": False, "message": "The public sandbox does not open a browser."}
        code, msg = self._start_agent_chrome()
        if code:
            return {"ok": False, "message": msg}
        from secretary.collectors.cdp import host_matches

        hosts = tuple(p.site_hosts) + tuple(p.signin_hosts)
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                pages = [pg for ctx in browser.contexts for pg in ctx.pages]
                mine = [pg for pg in pages if p.signin_url and str(getattr(pg, "url", "")) == p.signin_url]
                if not mine:
                    mine = [pg for pg in pages
                            if any(host_matches((read_url(str(getattr(pg, "url", "")))[1] or "").lower(), h)
                                   for h in hosts if h)]
                if mine:
                    page = mine[-1]
                else:
                    if not p.start_url.startswith("https://"):
                        return {"ok": False, "message": "This site has no https start page to open."}
                    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                    page = ctx.new_page()
                    page.goto(p.start_url, wait_until="domcontentloaded", timeout=20_000)
                page.bring_to_front()
        except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused / timeout
            return {"ok": False, "message": f"Could not reach Agent Chrome ({type(exc).__name__}). Start it in "
                                            "Settings -> Agent Chrome and press the button again."}
        if p.kind == "browser":
            return {"ok": True, "message": (f"已打開 {p.site_name}。如有需要請自行登入，準備好就講「搞掂」。"
                    if p.zh else f"{p.site_name} is open. Sign in yourself if needed, then reply “done” to retry.")}
        return {"ok": True, "message": ("Agent Chrome 已經打開咗登入頁。你自己登入，然後撳「我登入咗」或者回覆「登入咗」。"
                                        if p.zh else
                                        f"{p.site_name} is open in Agent Chrome. Sign in there yourself, then press "
                                        "\"I've signed in\" or reply \"done\".")}

    def _signin_state(self, p: PendingSignIn) -> str:
        """signed_in | signed_out | signing_in | not_open | no_chrome, from the open tabs' address and title."""
        from secretary.collectors import cdp as cdp_mod
        from secretary.collectors.sites import Site

        try:
            tabs = cdp_mod.open_tabs(self.settings.chrome_cdp_url)
        except cdp_mod.CDPConnectionError:
            return "no_chrome"
        try:  # read the pages themselves (never clicked): a Login button alone is not signed in
            tabs = cdp_mod.tabs_with_pages(self.settings.chrome_cdp_url, (*p.site_hosts, *p.signin_hosts))
        except Exception:  # noqa: BLE001 - keep the address-and-title view
            pass
        fake = Site(id=None, name=p.site_name, start_url=p.start_url or "https://invalid/", kind="other",
                    allowed_hosts=p.site_hosts, signin_hosts=p.signin_hosts)
        states = cdp_mod.site_signin_states([fake], tabs)
        return states[0]["state"] if states else "not_open"

    def _detect_and_save_outlook_account(self, conn: sqlite3.Connection) -> str:
        cur = self.settings.outlook_send_account.strip()
        local = cur.split("@", 1)[0].lower() if "@" in cur else ""
        corrupted = bool(cur) and (local.startswith(("olk-", "owa-")) or "stringsinformation" in local)
        if cur and not corrupted:
            return cur
        if corrupted:
            self.settings.outlook_send_account = ""
        if not self.allow_network:
            return ""
        from secretary.collectors import cdp as cdp_mod

        addr = cdp_mod.outlook_signed_in_email(self.settings.chrome_cdp_url)
        if addr and is_plain_address(addr):
            self.settings.outlook_send_account = addr
            try:
                repo.set_setting(conn, "override.outlook_send_account", addr)
            except Exception:  # noqa: BLE001 - best-effort persistence
                pass
            return addr
        return ""

    @staticmethod
    def _row_matches_words(text: str, words: tuple[str, ...]) -> bool:
        if not words:
            return True
        low = text.lower()
        for w in words:
            wl = (w or "").strip().lower()
            if not wl:
                continue
            if re.search(r"[\u4e00-\u9fff]", wl):
                if wl in low:
                    return True
            elif re.search(rf"\b{re.escape(wl)}\b", low):
                return True
        return False

    @staticmethod
    def _summarize_mail_rows(rows: list[str]) -> str:
        """Clean and group mail/notification rows so repeated course/sender names appear once."""
        from secretary.collectors.portal.browser_surface import strip_mail_noise

        parsed: list[tuple[str, str, bool, str]] = []
        time_re = re.compile(
            r"\b(\d{1,2}:\d{2}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:\s+\d{4})?)\b",
            re.I,
        )
        for raw in rows:
            s = strip_mail_noise(raw)
            if not s:
                continue
            unread = False
            if re.match(r"^unread\b", s, re.I):
                unread = True
                s = re.sub(r"^unread\b[\s:,-]*", "", s, count=1, flags=re.I).strip()
            tm = time_re.search(s)
            ts = tm.group(1) if tm else ""
            if tm:
                s = (s[:tm.start()] + " " + s[tm.end():]).strip(" |-–—:,")
                s = " ".join(s.split())
            # Strip trailing repeated prefix if Outlook/Gmail repeats the course/list title after ":" or ","
            group = ""
            subj = s
            # Pattern: "GROUP Subject: GROUP" or "GROUP Subject, GROUP" (greedy so full course title wins)
            m_rep = re.match(r"^([A-Z0-9][A-Z0-9 &/'\-]{8,90})\s+(.+?)\s*[:,\-]\s*\1\b.*$", s)
            if m_rep:
                group = m_rep.group(1).strip()
                subj = m_rep.group(2).strip(" |-–—:,")
            else:
                # Pattern: "GROUP Subject: ..." where a leading chunk starts the subject
                m_grp = re.match(r"^([A-Z][A-Z0-9 &/'\-]{10,80})\s+(.+)$", s)
                if m_grp:
                    group = m_grp.group(1).strip()
                    subj = m_grp.group(2).strip(" |-–—:,")
                    if group.lower() in subj.lower():
                        subj = re.sub(rf"\s*[:,\-]?\s*{re.escape(group)}\b.*$", "", subj, flags=re.I).strip(" |-–—:,")
            subj = re.sub(r"\s*[:,\-]\s*$", "", subj).strip()
            if not subj:
                subj = group
                group = ""
            parsed.append((group, subj[:140], unread, ts))

        # Keep grouping only when a group appears in >= 2 rows; otherwise list standalone.
        counts: dict[str, int] = {}
        for g, _sub, _u, _t in parsed:
            if g:
                counts[g.casefold()] = counts.get(g.casefold(), 0) + 1

        grouped_order: list[str] = []
        grouped_items: dict[str, list[str]] = {}
        standalone: list[str] = []
        for g, sub, unread, ts in parsed:
            line = f"{sub}{' (unread)' if unread else ''}{f' — {ts}' if ts else ''}"
            if g and counts.get(g.casefold(), 0) >= 2:
                key = g.casefold()
                if key not in grouped_items:
                    grouped_order.append(g)
                    grouped_items[key] = []
                if line not in grouped_items[key]:
                    grouped_items[key].append(line)
            else:
                full = f"{g}: {line}" if g else line
                if full not in standalone:
                    standalone.append(full)

        out: list[str] = []
        for g in grouped_order:
            items = grouped_items[g.casefold()]
            out.append(f"**{g}** ({len(items)} notification{'s' if len(items) != 1 else ''})")
            for it in items:
                out.append(f"- {it}")
        for it in standalone:
            out.append(f"- {it}")
        return "\n".join(out)

    def _live_outlook_inbox_lines(
        self,
        *,
        query_words: tuple[str, ...] = (),
        course: str | None = None,
        limit: int = 8,
    ) -> list[str]:
        """Read-only snapshot of rows from any open signed-in webmail tab (never opens or clicks)."""
        if not self.allow_network:
            return []
        try:
            from secretary.collectors import cdp as cdp_mod
            from secretary.collectors.portal.browser_surface import extract_list_rows, strip_mail_noise
            from secretary.collectors.sites import OUTLOOK_HOSTS

            mail_hosts = (*OUTLOOK_HOSTS, "mail.google.com")
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                bctx = browser.contexts[0] if browser.contexts else None
                if bctx is None:
                    return []
                pg = cdp_mod.find_signed_in_tab(bctx, mail_hosts)
                if pg is None:
                    return []
                rows = extract_list_rows(pg.content() or "", max_rows=25)
        except Exception:  # noqa: BLE001 - Chrome offline or tab closing
            return []
        cleaned = [strip_mail_noise(r)[:220] for r in rows]
        cleaned = [ln for ln in cleaned if ln]
        if not query_words:
            return cleaned[:limit]
        matched = [ln for ln in cleaned if self._row_matches_words(ln, query_words)]
        if course:
            key = course.replace(" ", "").lower()
            course_hits = [ln for ln in matched if key in ln.replace(" ", "").lower()]
            if course_hits:
                return course_hits[:limit]
        return matched[:limit]

    def _signin_handback(self, conn: sqlite3.Connection, intent: SignInHandbackIntent,
                         now: datetime) -> IntentExecutionResult:
        zh = intent.reply_language == "zh-HK"
        p = self.pending_signin()
        if intent.action == "open":
            if intent.site:  # "open sign in for Blackboard": a new hand-off for that site, no task to resume
                site = self._site_for(conn, name=intent.site, now=now)
                if site is None:
                    return self._text_result(site_admin.unknown_site_text(conn, intent.site), "sign_in")
                if p is None or p.site_name != site.name:
                    p = self._remember_signin(conn, site.start_url, now=now, goal=None, signin_url=None, zh=zh,
                                              site=site)
            if p is None:
                repo.ensure_default_sites(conn, now=now)
                sites = repo.list_sites(conn, enabled_only=True)
                signed_out = [s for s in sites if s.last_status == "signed_out"]
                chosen = signed_out[0] if signed_out else (sites[0] if len(sites) == 1 else None)
                if chosen is not None:
                    p = self._remember_signin(conn, chosen.start_url, now=now, goal=None, signin_url=None, zh=zh,
                                              site=chosen)
                elif sites:
                    names = ", ".join(s.name for s in sites)
                    return self._text_result(
                        f"我唔會代你打密碼。你想開邊個網站登入？（{names}）講「開 <網站> 登入頁」，或者去 Settings → Agent Chrome 撳 Open to sign in。"
                        if zh else
                        f"I never type passwords for you. Tell me which site to open — e.g. \"open sign in for {sites[0].name}\" "
                        f"({names}) — or open Settings → Agent Chrome and press Open to sign in.",
                        "sign_in",
                    )
                else:
                    return self._text_result(
                        "你仲未加入任何網站。去 Settings → Mail account 或者 Setup guide 先加入 Outlook 或你嘅學校網站。"
                        if zh else
                        "No sites are added yet. Open Settings → Mail account (or the setup guide) to add Outlook or your school site first.",
                        "sign_in",
                    )
            if p.kind != "browser" and self.allow_network and self._signin_state(p) == "signed_in":
                self._signins.pop(p.id, None)
                if "outlook" in p.site_name.casefold():
                    acct = self._detect_and_save_outlook_account(conn)
                    acct_note = f" ({acct})" if acct else ""
                    lines = self._live_outlook_inbox_lines(limit=6)
                    if lines:
                        summary = self._summarize_mail_rows(lines)
                        msg = (
                            f"你已經登入咗 Outlook{acct_note}。最新收件匣電郵：\n{summary}"
                            if zh else
                            f"You're already signed in to Outlook{acct_note}. Latest inbox emails:\n{summary}"
                        )
                    else:
                        msg = (
                            f"你已經登入咗 Outlook{acct_note}。話我知你想查邊封電郵。"
                            if zh else
                            f"You're already signed in to Outlook{acct_note}. Ask me what you want to check in your inbox."
                        )
                    return self._text_result(msg, "sign_in")
                return self._text_result(
                    f"你已經登入咗 {p.site_name}。" if zh else f"You're already signed in to {p.site_name}.",
                    "sign_in",
                )
            out = self.open_signin(p.id)
            return IntentExecutionResult(summary_text=out["message"], card_tool_name="render_signin_card",
                                         card_payload=signin_card(p, note=out["message"] if p.kind == "browser"
                                                                  or not out["ok"] else ""))
        if p is None:
            return self._text_result("冇登入等緊你，或者張登入卡已經過咗 15 分鐘。再叫我做一次就得。" if zh else
                                     "No sign-in is waiting (a sign-in card lasts 15 minutes). Ask me again and I "
                                     "pause at the sign-in page.", "sign_in")
        if intent.action == "cancel":
            self._signins.pop(p.id, None)
            return self._text_result("好，取消咗，我冇再做嗰件事。" if zh else
                                     f"Cancelled. I did not carry on with {p.site_name}.", "sign_in")
        if p.kind == "your_step":  # the owner did (or skipped) the T3 step by hand: nothing is pressed by the agent
            self._signins.pop(p.id, None)
            return self._text_result("多謝，嗰一步係你自己做，我冇撳任何嘢。" if zh else
                                     f"Thanks. {p.step} was yours to do; I did not press anything.", "sign_in")
        # hand-back ("done"): check, then carry on with the same task
        if p.goal and p.target_url:
            self._signins.pop(p.id, None)
            text, offer, again = self._run_portal_goal_full(
                conn, RunPortalGoalIntent(url=p.target_url, goal=p.goal, reply_language="zh-HK" if zh else "en"), now)
            if again is not None:
                if again.kind == "browser":
                    return IntentExecutionResult(summary_text=signin_text(again), card_tool_name="render_signin_card",
                                                 card_payload=signin_card(again))
                note = ("我仲見到登入頁，即係未登入好。" if zh else
                        f"You still look signed out of {again.site_name}: the tab is on the sign-in page.")
                return IntentExecutionResult(summary_text=note + "\n" + signin_text(again),
                                             card_tool_name="render_signin_card",
                                             card_payload=signin_card(again, note=note))
            head = "多謝，你已經登入，我繼續做。" if zh else "Thanks, you're signed in. I carried on:"
            return dc_replace(self._text_result(text if p.kind == "browser" else head + "\n" + text,
                                                "portal_goal"), offer=offer)
        state = self._signin_state(p)
        if state == "signed_in":
            self._signins.pop(p.id, None)
            extra = ""
            if "outlook" in p.site_name.casefold():
                acct = self._detect_and_save_outlook_account(conn)
                if acct:
                    extra = (f" 已自動記低你嘅 Outlook 帳戶（{acct}）。" if zh else
                             f" Detected your Outlook account ({acct}) for drafts and sending.")
                lines = self._live_outlook_inbox_lines(limit=5)
                if lines:
                    head_lines = "\n最新收件匣電郵：\n" if zh else "\nLatest emails in your inbox:\n"
                    extra += head_lines + self._summarize_mail_rows(lines)
            return self._text_result((f"已確認你登入咗 {p.site_name}。下次收集會讀佢。{extra}" if zh else
                                     f"Checked: you're signed in to {p.site_name}. The next collect reads it.{extra}"),
                                     "sign_in")
        note = {"no_chrome": "Agent Chrome is not open, so I can't see the sign-in.",
                "not_open": f"I can't see a {p.site_name} tab in Agent Chrome.",
                "unknown": f"I can't tell yet: the {p.site_name} page shows no Sign out. Open the page you use "
                           "after signing in, then reply \"done\" again.",
                }.get(state, f"You still look signed out of {p.site_name}: the tab is on the sign-in page.")
        if zh:
            note = {"no_chrome": "Agent Chrome 未開，我睇唔到你登入咗未。",
                    "not_open": f"Agent Chrome 冇 {p.site_name} 嘅分頁。",
                    "unknown": f"我未分到：{p.site_name} 個頁面冇「登出」。打開你登入後用嘅頁面，再回覆「登入咗」。"
                    }.get(state, "我仲見到登入頁，即係未登入好。")
        return IntentExecutionResult(summary_text=note + "\n" + signin_text(p), card_tool_name="render_signin_card",
                                     card_payload=signin_card(p, note=note))

    # -- browser steps that wait for the owner (signed T2 card, then carried on in the same tab) --

    def _remember_browser_step(self, res, goal: str, allowed_hosts: tuple[str, ...], *, zh: bool,  # noqa: ANN001
                               now: datetime, approved: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        if res.status != "needs_approval" or res.approval_request is None:
            return None
        steps = self._browser_steps
        now = self._now()  # the card's own clock: the tab is live now, whatever day the request carries
        for k in [k for k, v in steps.items() if (now - v.created).total_seconds() > BROWSER_STEP_TTL_S]:
            steps.pop(k, None)
        step = PendingBrowserStep(id=secrets.token_hex(6), approval=res.approval_request, goal=goal,
                                  allowed_hosts=allowed_hosts, zh=zh, created=now, approved=approved)
        steps[step.id] = step
        return browser_step_offer(step)

    def latest_browser_step_offer(self) -> dict[str, Any] | None:
        steps = self._browser_steps
        now = self._now()
        live = [v for v in steps.values() if (now - v.created).total_seconds() <= BROWSER_STEP_TTL_S]
        return browser_step_offer(max(live, key=lambda v: v.created)) if live else None

    def _execute_browser_step(self, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Runs only after a verified, single-use approval of this exact step. Finds the tab that is
        still open at that step, checks the page and the element again, does the one step, then lets the
        agent carry on with the same limits."""
        steps = self._browser_steps
        step = steps.pop(str(target), None)
        if step is None:
            return {"ok": False, "message": "That browser step has expired. Ask me again from the start."}
        if browser_step_arguments(step.approval) != {k: arguments.get(k) for k in browser_step_arguments(step.approval)}:
            return {"ok": False, "message": "The approval does not match that browser step, so nothing was done."}
        zh = step.zh
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                pages = [pg for ctx in browser.contexts for pg in ctx.pages
                         if str(getattr(pg, "url", "")) == step.approval.url]
                if not pages:
                    return {"ok": False, "message": ("嗰個分頁已經閂咗，冇做任何嘢。" if zh else
                                                     "That tab is closed, so nothing was done.")}
                page = pages[-1]
                surface = PlaywrightBrowserSurface(page, allowed_hosts=step.allowed_hosts, extra_danger=extra_danger,
                                                    sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                outcome = execute_approved_action(surface, step.approval)
                if outcome.status != "ok" and surface.signin_seen:
                    return {"ok": False, "message": (
                        "學校登入頁要你打密碼（之前嘅登入已經過期）。喺 Agent Chrome 自己登入，再叫我。" if zh else
                        "Your school's sign-in page asked for your password (the saved sign-in has ended). Sign in yourself in Agent "
                        "Chrome (Settings -> Agent Chrome -> Open to sign in), then ask me again.")}
                if outcome.status != "ok":
                    msg = {"stale": "The page changed since you approved, so I did not press it.",
                           "blocked": f"I stopped at that step ({outcome.message or 'it is blocked'})."}.get(
                        outcome.status, f"The step did not run ({outcome.message}).")
                    return {"ok": False, "message": msg}
                res = self._drive_portal(page, surface, step.goal, step.allowed_hosts, max_steps=12,
                                         approved=(*step.approved, step.approval))
                if res.status not in ("signed_out", "needs_approval"):
                    try:
                        page.close()
                    except Exception:
                        pass
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"Could not reach Agent Chrome ({type(exc).__name__})."}
        offer = self._remember_browser_step(res, step.goal, step.allowed_hosts, zh=zh, now=self._now(),
                                            approved=(*step.approved, step.approval))
        text = _portal_reply(res, zh=zh, card=False)
        if offer is not None:
            text += ("\n講「繼續瀏覽器步驟」攞下一張批准卡。" if zh else
                     "\nSay \"continue browser step\" to get the approval card for the next step.")
        return {"ok": True, "message": text}

    def _recipe_command(self, conn: sqlite3.Connection, intent: IntentUnion, now: datetime) -> str:
        """Show (T0), start or cancel teaching, replay (T1): nothing here stores a recipe."""
        repo.ensure_default_sites(conn, now=now)
        site = site_admin.find_site(conn, intent.name)
        if site is None:
            return site_admin.unknown_site_text(conn, intent.name)
        if isinstance(intent, ShowRecipeIntent):
            return recipe_admin.describe_recipe(site)
        if not self.allow_network:
            return "Teaching and replaying sites are off in the public sandbox."
        try:
            if isinstance(intent, TeachSiteIntent):
                if intent.action == "cancel":
                    return recipe_admin.teach_cancel(conn, site, db_key=str(self.db_path), now=now)
                return recipe_admin.teach_start(conn, site, db_key=str(self.db_path),
                                                cdp_url=self.settings.chrome_cdp_url, now=now)
            return recipe_admin.replay(conn, site, cdp_url=self.settings.chrome_cdp_url, now=now,
                                       extra_danger=danger_words_from(self.settings.portal_danger_words))["message"]
        except SiteError as exc:
            return str(exc)

    def _named_site_goal(self, text: str, lang: str) -> IntentUnion | None:
        """"open PolyU eStudent and recommend a course to add to my cart": a browse task on one of the owner's
        own sites, named instead of pasted. It runs from that site's start page with the same limits as a pasted
        address (reads by itself, changes wait for a card, T3 never)."""
        m = _NAMED_GOAL_RE.match(text or "")
        if m:
            candidates, goal = [m.group("site").strip(" ,")], m.group("goal").strip()
        else:
            # "find a suitable course on eStudent and add it to my cart": a task verb and "on/in <site>"
            if not _TASK_VERB_RE.search(text or "") or _LOCAL_DATA_RE.search(text or ""):
                return None  # "show my deadlines on Canvas" is answered from mail and portal data already read
            candidates = [x.group("site").strip(" ,") for x in _ON_SITE_RE.finditer(text or "")]
            goal = (text or "").strip()
        if len(goal) < 3 or not candidates:
            return None
        from secretary.collectors import sites as site_profiles

        conn = connect(self.db_path)
        site = None
        try:
            repo.ensure_default_sites(conn, now=self._now())
            enabled = [x for x in repo.list_sites(conn) if x.enabled]
            codes = {c.casefold() for c in site_profiles.school_domains()}
            my_hosts = [site_profiles.host_of(x.start_url) for x in enabled]
            for raw_name in candidates:
                key = " ".join(w for w in raw_name.casefold().split() if w not in codes and w != "my")
                site = next((x for x in enabled if x.name.casefold() in (key, raw_name.casefold())), None)
                if site is not None:
                    break
                portal, _options = site_profiles.find_portal(raw_name, hosts=my_hosts)
                if portal is not None:
                    site = next((x for x in enabled if
                                 site_profiles.host_of(x.start_url) == site_profiles.host_of(portal["start_url"])), None)
                    if site is None:
                        say = f"add my {portal['school']} {portal['label']}"
                        return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                            f"{portal['label']} 未喺你嘅 Sites。講「{say}」，批准張卡，再叫我。"
                            if lang == "zh-HK" else
                            f"{portal['label']} is not in your Sites yet. Say \"{say}\", "
                            "approve the card, then ask me again."))
                    break
        finally:
            conn.close()
        if site is None:
            return None
        return RunPortalGoalIntent(url=site.start_url, goal=f"{goal} (on {site.name})"[:400], reply_language=lang)

    def _tab_add(self, intent: AddSiteIntent, lang: str) -> IntentUnion:
        """"add this tab as eStudent": the address of the page the owner opened in Agent Chrome. The owner did
        not type it, so it is always shown on a card first."""
        from secretary.collectors import cdp as cdp_mod

        zh = lang == "zh-HK"
        try:
            tabs = cdp_mod.open_tabs(self.settings.chrome_cdp_url)
        except cdp_mod.CDPConnectionError:
            return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                "Agent Chrome 未開。喺 Settings → Agent Chrome 開佢，打開個頁，再講一次。" if zh else
                "Agent Chrome is not open. Start it in Settings → Agent Chrome, open the page, then say it again."))
        pages = [t for t in tabs if t["url"].startswith("https://")
                 and not cdp_mod.is_identity_host((read_url(t["url"])[1] or "").lower())]
        if not pages:
            return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                "Agent Chrome 冇開住任何 https 網頁。" if zh else
                "No https page is open in Agent Chrome. Open the site's page there first."))
        return AddSiteIntent(name=intent.name, url=pages[0]["url"][:500])  # Chrome lists the newest tab first

    def _typed_add_ok(self, intent: AddSiteIntent, user_text: str) -> bool:
        conn = connect(self.db_path)
        try:
            repo.ensure_default_sites(conn, now=self._now())
            site = site_admin.plan_add(conn, name=intent.name, url=intent.url, preset_code=None)
            return site_admin.typed_add_ok(site, intent.url or "", user_text)
        except SiteError:
            return False  # the card path then explains what is wrong
        finally:
            conn.close()

    def _admin_problem(self, intent: IntentUnion) -> str | None:
        conn = connect(self.db_path)
        try:
            self._admin_plan(conn, intent)
            return None
        except (settings_edit.SettingEditError, SiteError) as exc:
            return str(exc)
        finally:
            conn.close()

    def _bind_admin(self, intent: IntentUnion, target: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            planned_target, args, _ = self._admin_plan(conn, intent)
        except (settings_edit.SettingEditError, SiteError):
            return {"stale": True}
        finally:
            conn.close()
        return args if planned_target == target else {"stale": True}

    def _plan_for_target(self, conn: sqlite3.Connection, target: str) -> mydata.DeletePlan | None:
        scope, _, key = str(target).partition(":")
        vault = self.open_vault() if scope == "personal_detail" else None
        try:
            return mydata.plan_delete(conn, scope, key, vault=vault)
        finally:
            if vault is not None:
                vault.close()

    def _forget_plan(self, conn: sqlite3.Connection, intent: ForgetDataIntent) -> mydata.DeletePlan | None:
        """Find the ONE thing the owner's words name, or None (the card is then not made). Ids come
        from the stored rows, never from the model."""
        if intent.scope == "notes_index":
            return self._plan_for_target(conn, "notes_index:all")
        if intent.scope == "personal_detail":
            return self._plan_for_target(conn, f"personal_detail:{intent.detail_key or ''}")
        if intent.scope == "item":
            raw = str(intent.item_id or "").strip().lstrip("#")
            iid = int(raw) if raw.isdigit() else resolve_item_id(conn, None, intent.title_hint)
            return self._plan_for_target(conn, f"item:{iid}") if iid is not None else None
        hint = (intent.source_hint if intent.scope == "source" else intent.contact_hint) or ""
        if intent.scope == "contact":
            contacts = repo.list_contacts(conn)
            if "@" in hint:
                addr = hint.strip().strip("<>").lower()
                return self._plan_for_target(conn, f"contact:{addr}") if any(c["address"] == addr for c in contacts) else None
            exact = [c for c in contacts if c["name"].casefold() == hint.strip().casefold()]
            if len(exact) == 1:
                return self._plan_for_target(conn, f"contact:{exact[0]['address']}")
            tokens = _hint_tokens(hint, None)
            hits = [c for c in contacts if tokens and all(t in f"{c['name']} {c['address']}".lower() for t in tokens)]
            return self._plan_for_target(conn, f"contact:{hits[0]['address']}") if len(hits) == 1 else None
        sources = conn.execute("SELECT id, name FROM source WHERE kind != 'decoy' ORDER BY id").fetchall()
        if "@" in hint:
            needle = hint.strip().strip("<>").lower()
            hits = [r for r in sources if needle in r["name"].lower()]
            sid = int(hits[0]["id"]) if len(hits) == 1 else None
        else:
            tokens = _hint_tokens(hint, None)
            sid = _pick_unique(sources, tokens, lambda r: r["name"].lower()) if tokens else None
        return self._plan_for_target(conn, f"source:{sid}") if sid is not None else None

    def _bind_forget(self, target: str) -> dict[str, Any]:
        """The exact ids, signed into the approval token: Approve deletes these and nothing else."""
        conn = connect(self.db_path)
        try:
            plan = self._plan_for_target(conn, target)
            return {"plan": plan.arguments() if plan is not None else {}}
        finally:
            conn.close()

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

    async def preview_t2(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The "Leaves this device" box for an approval card (docs/PRIVACY_PROOF_SPEC.md C1)."""
        return await asyncio.to_thread(self._preview_sync, action_type, target, arguments)

    def _preview_sync(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Built from the signed arguments; stored rows only fill in lines the arguments do not carry."""
        fields: list[tuple[str, str]] = []
        if action_type in ("export_calendar", "export_study_plan") and str(target).isdigit():
            conn = connect(self.db_path)
            try:
                if action_type == "export_calendar":
                    row = repo.item_with_source(conn, int(target))
                    if row is not None:
                        when = "(no date)"
                        if row["due_at"]:
                            local = datetime.fromisoformat(row["due_at"]).astimezone(self.settings.tz)
                            when = local.strftime("%a %d %b %Y, %H:%M") if row["time_known"] else local.strftime(
                                "%a %d %b %Y (no time given)")
                        fields = [("Event title", f"{row['title']}"), ("When", when)]
                else:
                    try:
                        view = study_flow.plan_view(conn, self.settings, int(target))
                    except study_flow.StudyPlanError:
                        view = {"blocks": []}
                    fields = [("Study block", f"{b['title']}: {b['start']} to {b['end']}")
                              for b in view["blocks"] if b["status"] == "planned"][:50]
            finally:
                conn.close()
        prev = outbound_preview.preview(action_type, arguments, self.settings, fields=fields)
        channel = {"send_email": "email", "scout_url": "scout_url"}.get(action_type)
        if channel and prev["leaves_device"]:
            # the outbound guard over exactly what the box shows (masked hits only, never the values)
            text = "\n".join(f["value"] for f in prev["fields"])
            conn = connect(self.db_path)
            vault = self.open_vault()
            try:
                verdict = outbound.check_outbound(conn, vault, text, channel=channel)
            finally:
                if vault is not None:
                    vault.close()
                conn.close()
            prev["warnings"] = [f"Contains {h}." for h in verdict.hits]
            if not verdict.ok:
                prev["warnings"].append("This will be blocked: it holds a value that must never leave this PC.")
        return prev

    async def describe_t2_target(self, intent: IntentUnion, target: str) -> str:
        return await asyncio.to_thread(self._describe_t2_sync, intent, target)

    def _describe_t2_sync(self, intent: IntentUnion, target: str) -> str:
        """What the approval card says, so the owner sees WHICH item, not just an id."""
        conn = connect(self.db_path)
        try:
            if isinstance(intent, ExportStudyPlanIntent):
                return study_flow.describe_for_approval(conn, self.settings, int(target))
            if isinstance(intent, ForgetDataIntent):
                return self._describe_forget(conn, target)
            if isinstance(intent, ADMIN_CARD_INTENTS):
                try:
                    return self._admin_plan(conn, intent)[2]
                except (settings_edit.SettingEditError, SiteError) as exc:
                    return f"Not possible any more: {exc}"
            if isinstance(intent, ScoutOpportunityIntent):
                opp = repo.get_opportunity(conn, int(target))
                if opp is None:
                    return f"Opportunity #{target}"
                text = f"Open the link for opportunity #{target} {opp.name}: {opp.official_url or '(no link)'}"
                if opp.official_url and not is_allowed_url(opp.official_url):
                    text += (" This link came from an email and has not been checked; "
                             "opening it tells the sender you read the mail.")
                return text
            if isinstance(intent, WatchSiteIntent):
                return (f"Check {intent.site_name} every {intent.every_min} minutes for {intent.days} days for: "
                        f"{intent.goal}. Agent Chrome opens {intent.url} signed in as you and only reads; it never "
                        "presses Add, Confirm, Submit, Pay or any step that needs a card. You get a message when the "
                        "answer changes. Say \"stop watching\" with its number to stop.")
            if isinstance(intent, ArchiveMailIntent):
                src = self._archive_source(conn, int(target)) or {}
                return (f"Archive in Gmail the mail \"{src.get('subject', '')}\" (item #{target}). It leaves your "
                        "Gmail inbox and stays in All Mail; nothing is deleted, sent or marked read. You can move it "
                        "back to the inbox in Gmail.")
            row = repo.item_with_source(conn, int(target))
            label = f"#{target} {('[' + row['course'] + '] ') if row and row['course'] else ''}{row['title'] if row else ''}"
            if isinstance(intent, StageDraftIntent):
                return f"Write a question email draft (not sent) about {label}"
            return f"Make a calendar file (.ics) for {label}"
        finally:
            conn.close()

    def _describe_forget(self, conn: sqlite3.Connection, target: str) -> str:
        """What the approval card says: what goes, how many, and what stays. Mail-derived names are escaped."""
        plan = self._plan_for_target(conn, target)
        if plan is None:
            return "Delete: nothing matches any more."
        esc = messages.esc
        lines = [f"Delete {esc(plan.label)}: {plan.counts_line()}. This cannot be undone."]
        shown = plan.ids.get("item_ids", [])[:5]
        if plan.scope == "source" and shown:
            titles = "; ".join(f"#{r['id']} {esc(r['title'])}" for r in conn.execute(
                f"SELECT id, title FROM item WHERE id IN ({','.join('?' * len(shown))}) ORDER BY id", shown))
            lines.append(f"Items include: {titles}" + (" ..." if len(plan.ids["item_ids"]) > len(shown) else ""))
        if plan.mute:
            lines.append("I will also skip that sender from now on.")
        if plan.scope == "item":
            lines.append("The message body is erased; a blank row stays so the same mail is not read again.")
        if plan.scope == "notes_index":
            lines.append("Your notes files are not touched; the index is rebuilt on the next collect.")
        return "\n".join(lines)

    def _execute_forget(self, conn: sqlite3.Connection, target: str, arguments: dict[str, Any],
                        now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval, and deletes exactly the signed ids."""
        plan_args = arguments.get("plan")
        if not isinstance(plan_args, dict) or f"{plan_args.get('scope')}:{plan_args.get('key')}" != target:
            return {"ok": False, "message": "The approval does not match this delete. Nothing was deleted."}
        token_id = str(arguments.get("approval_token_id") or "")
        vault = self.open_vault() if plan_args.get("scope") == "personal_detail" else None
        try:
            done = mydata.execute_delete(conn, vault, plan_args, now=now, tier="T2", mute_threshold=MUTE_AFTER,
                                         run_ref=token_id or f"forget-{target}")
        except mydata.DeleteError as exc:
            return {"ok": False, "message": str(exc)}
        finally:
            if vault is not None:
                vault.close()
        action_id = repo.create_action(conn, kind="forget_data", payload={
            "scope": done["scope"], "counts": done["counts"], "approval_token_id": token_id}, proposed_at=now)
        repo.decide_action(conn, action_id, "approved", decided_at=now, result="deleted on owner approval")
        return {"ok": True, "action_id": action_id, "counts": done["counts"],
                "message": mydata.result_text(done["scope"], done["counts"])}

    def _execute_admin(self, conn: sqlite3.Connection, action_type: str, target: str, arguments: dict[str, Any],
                       now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval, on exactly the signed values."""
        if arguments.get("stale"):
            return {"ok": False, "message": "This changed before the card was made. Nothing changed; ask again."}
        if action_type == "change_setting":
            if target != f"setting:{arguments.get('setting_key')}":
                return {"ok": False, "message": "The approval does not match this setting. Nothing changed."}
            try:
                return {"ok": True, "message": settings_edit.apply_change(conn, self.settings, arguments, now=now)}
            except settings_edit.SettingEditError as exc:
                return {"ok": False, "message": str(exc)}
        if action_type == "add_site":
            return site_admin.execute_add(conn, target, arguments, now=now)
        if action_type == "edit_site":
            if target != f"site:{arguments.get('site_id')}":
                return {"ok": False, "message": "The approval does not match this site. Nothing changed."}
            return site_admin.apply_edit(conn, arguments, now=now, via="chat")
        if action_type in ("save_recipe", "delete_recipe"):
            if target != f"site:{arguments.get('site_id')}":
                return {"ok": False, "message": "The approval does not match this site. Nothing changed."}
            if action_type == "delete_recipe":
                return recipe_admin.apply_delete(conn, arguments, now=now, via="chat")
            result = recipe_admin.apply_save(conn, arguments, now=now, via="chat")
            if result.get("ok"):
                portal_teach.drop_finished(str(self.db_path), int(arguments["site_id"]))
            return result
        return site_admin.execute_remove(conn, target, arguments, now=now)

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
        if not self._detect_and_save_outlook_account(conn):
            return ("Set your Outlook email address in Settings → Email sending and notes folder "
                    "(or OUTLOOK_SEND_ACCOUNT in .env) so I know which account to save drafts to.")
        if repo.is_paused(conn):
            return "The agent is paused, so no email is sent. Send /resume first."
        if repo.count_sends_since(conn, self._day_start(now)) >= s.email_send_max_per_day:
            return f"You have reached today's limit of {s.email_send_max_per_day} emails. Nothing was sent."
        return None

    _SELF_EMAIL_RE = re.compile(
        r"\b(?:to\s+myself|email\s+myself|send\s+myself|message\s+myself|to\s+me)\b|寄俾我自己|俾我自己|俾自己",
        re.IGNORECASE,
    )

    def _owner_recipients(self, conn: sqlite3.Connection,
                          user_text: str) -> tuple[list[str], list[str], dict[str, str]]:
        """Recipients from the owner only: addresses typed in his own message, or contacts he
        saved whose name he wrote (or explicit 'myself' -> his own Outlook address). Addresses
        inside stored mail, LMS pages or PDFs, the model's output and the source mail's sender
        are never used. After "cc" they go to Cc."""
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
        self_m = self._SELF_EMAIL_RE.search(user_text)
        own_acct = self.settings.outlook_send_account.strip().lower()
        if self_m and is_plain_address(own_acct):
            add(own_acct, self_m.start(), "typed")
        return to, cc, sources

    def _email_verdict(self, conn: sqlite3.Connection, email: OutgoingEmail, now: datetime) -> outbound.OutboundVerdict:
        """The outbound guard over the exact From/To/Cc/subject/body. A decoy or canary blocks; one of the
        owner's own details is only a warning on the card (docs/PRIVACY_PROOF_SPEC.md A2)."""
        text = "\n".join([email.from_account, *email.to, *email.cc, email.subject, email.body])
        vault = self.open_vault()
        try:
            return outbound.check_outbound(conn, vault, text, channel="email")
        finally:
            if vault is not None:
                vault.close()

    @staticmethod
    def _email_held_back(conn: sqlite3.Connection, verdict: outbound.OutboundVerdict, now: datetime) -> str:
        outbound.record_block(conn, "email", verdict, now=now)
        return ("I held this email back: it contains text that must never leave this PC "
                "(a planted privacy canary or a prompt marker). Nothing was staged or sent.")

    def _prepare_send_sync(self, intent: IntentUnion, target: str | None, user_text: str) -> SendPreparation | str:
        if not isinstance(intent, SendEmailIntent):
            return "That is not an email request."
        if detect_injection(user_text, owner_chat=True):
            return _INJECTION_REPLY
        now = self._now()
        conn = connect(self.db_path)
        try:
            if (blocked := self._send_blocker(conn, now)) is not None:
                return blocked
            if not target or not str(target).isdigit() or int(target) == 0:
                if intent.item_id or _NUM_ID_RE.search(user_text):
                    return ("Which item is the email about? Give its #number, or its course code and title, "
                            "e.g. \"email chan@polyu.edu.hk about #12: can I submit on Friday?\"")
                to, cc, sources = self._owner_recipients(conn, user_text)
                if not to:
                    return ("Who should I email, and what should it say? For example: "
                            "\"send an email to myself: reminder\" or \"email prof@polyu.edu.hk: can we meet?\"")
                if len(to) + len(cc) > MAX_RECIPIENTS:
                    return f"At most {MAX_RECIPIENTS} recipients (To and Cc) per email."
                parts = _QUESTION_SPLIT.split(user_text, maxsplit=1)
                if len(parts) == 2 and parts[1].strip():
                    body = _CC_TAIL.sub(" ", parts[1]).strip()[:1500]
                else:
                    raw_q = _owner_question(user_text, intent.question)
                    cleaned = re.sub(
                        r"^\s*(?:please\s+|help\s+me\s+)?(?:send|write|compose)\s+(?:an?\s+)?(?:e-?mail|mail|message)"
                        r"(?:\s+to\s+(?:myself|me|[\w.%+-]+@[\w.-]+))?\s*",
                        "",
                        raw_q,
                        flags=re.IGNORECASE,
                    ).strip(" :,-")
                    body = cleaned or "Hello,\n\n(Drafted via Campus Secretary)"
                first_line = body.splitlines()[0].strip()[:80]
                subject = (first_line if first_line and not first_line.startswith("Hello,")
                           else "Message from Campus Secretary")[:200]
                return self._signed_send_prep(conn, "0", to, cc, sources, subject, body, now)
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
            return self._signed_send_prep(conn, str(target), to, cc, sources, subject, body, now)
        finally:
            conn.close()

    def _send_prep(self, conn: sqlite3.Connection, target: str, subject: str, body: str, owner_request: str,
                   now: datetime) -> SendPreparation | str:
        """An email the agent loop wrote, made into the same signed Send email card as a typed request: the
        same item, recipient (typed by the owner or a saved contact he named), outbound and limit checks."""
        if detect_injection(owner_request, owner_chat=True) or detect_injection(f"{subject}\n{body}"):
            return _INJECTION_REPLY
        if (blocked := self._send_blocker(conn, now)) is not None:
            return blocked
        if not target or not str(target).isdigit():
            return "Which item is the email about? Give its #number, then ask me again."
        row = repo.item_with_source(conn, int(target))
        if not row or row["status"] != "active":
            return f"No open item #{target}."
        if row["suspicious"]:
            return f"#{target} is flagged suspicious, so no email can come from it. Do not reply to that message."
        to, cc, sources = self._owner_recipients(conn, owner_request)
        if not to:
            return ("Who should get it? Type their address in your message, or save a contact first: "
                    "\"save contact name@polyu.edu.hk as Dr Chan\".")
        if len(to) + len(cc) > MAX_RECIPIENTS:
            return f"At most {MAX_RECIPIENTS} recipients (To and Cc) per email."
        return self._signed_send_prep(conn, str(target), to, cc, sources, subject.strip()[:200], body.strip(), now)

    def _signed_send_prep(self, conn: sqlite3.Connection, target: str, to: list[str], cc: list[str],
                          sources: dict[str, str], subject: str, body: str, now: datetime) -> SendPreparation | str:
        try:
            email = OutgoingEmail(from_account=self.settings.outlook_send_account.strip().lower(),
                                  to=tuple(to), cc=tuple(cc), subject=subject, body=body).validate()
        except EmailValidationError as exc:
            return f"I can't stage that email: {exc}."

        verdict = self._email_verdict(conn, email, now)
        if not verdict.ok:
            return self._email_held_back(conn, verdict, now)
        warnings = tuple(f"This email contains: {h}. Check that you mean to send it." for h in verdict.hits)

        fields = email.as_signed_fields()
        mode = self.settings.email_send_mode
        verb = "Send this email" if mode == "send" else "Save this email to your Outlook Drafts (not sent)"
        diff_summary = (f"{verb} from Outlook ({email.from_account}):\n"
                        f"To: {', '.join(email.to)}\n"
                        + (f"Cc: {', '.join(email.cc)}\n" if email.cc else "")
                        + f"Subject: {email.subject}\n\n{email.body}")
        if warnings:
            diff_summary += "\n\n" + "\n".join(f"⚠ {w}" for w in warnings)
        return SendPreparation(
            arguments={"email": fields, "item_id": str(target), "recipient_sources": sources, "mode": mode},
            email=fields,
            diff_summary=diff_summary,
            warnings=warnings,
        )

    def restage_email_approval(
        self,
        broker: ApprovalBroker,
        *,
        token_id: str,
        to: list[str],
        cc: list[str],
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        """Validate owner edits on a pending email card, revoke the old token, and issue a fresh signed token."""
        old = broker.peek(token_id)
        if old is None or old.action_type != "send_email":
            raise ValueError("That email card has expired or is no longer pending.")
        now = self._now()
        conn = connect(self.db_path)
        try:
            if (blocked := self._send_blocker(conn, now)) is not None:
                raise ValueError(blocked)
            item_id = str(old.arguments.get("item_id") or old.target or "0")
            if item_id.isdigit() and int(item_id) != 0:
                row = repo.item_with_source(conn, int(item_id))
                if not row or row["status"] != "active" or row["suspicious"]:
                    raise ValueError(f"#{item_id} is no longer an open, trusted item.")
            clean_to = [a.strip().lower() for a in to if a and a.strip()]
            clean_cc = [a.strip().lower() for a in cc if a and a.strip()]
            sources = {a: "typed" for a in (*clean_to, *clean_cc)}
            prep = self._signed_send_prep(conn, item_id, clean_to, clean_cc, sources, subject.strip(), body.strip(), now)
            if isinstance(prep, str):
                raise ValueError(prep)
        finally:
            conn.close()
        broker.revoke(token_id)
        proposal = broker.propose(
            action_type="send_email",
            target=item_id,
            arguments=prep.arguments,
            diff_summary=prep.diff_summary,
        )
        preview = outbound_preview.preview(
            "send_email", proposal.arguments, self.settings
        )
        return {
            "tier": "T2S",
            "preview": preview,
            "token_id": proposal.token_id,
            "signature": proposal.signature,
            "action_type": proposal.action_type,
            "target": proposal.target,
            "arguments": proposal.arguments,
            "email": prep.email,
            "warnings": list(prep.warnings),
            "diff_summary": proposal.diff_summary,
            "expires_at": proposal.expires_at,
            "require_diff_ack": proposal.require_diff_ack,
        }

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
        verdict = self._email_verdict(conn, email, now)  # checked again at Send, not only on the card
        if not verdict.ok:
            outbound.record_block(conn, "email", verdict, now=now)
            return refuse("Not sent: the email holds text that must never leave this PC. Nothing was sent.")
        if tid != 0:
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
        elif outcome.status == "uncertain":
            msg = (f"Uncertain: Outlook reported {outcome.error_type} while sending. "
                   "Check your Sent Items before retrying so you do not send a duplicate.")
        elif outcome.status == "saved_to_drafts" and outcome.error_type:
            msg = (f"Not sent: Outlook reported {outcome.error_type}. The email was saved in your Outlook "
                   "Drafts; send it from there.")
        elif outcome.status == "saved_to_drafts":
            msg = f"Saved {at} to your Outlook Drafts (not sent). Send it from Outlook."
        else:
            msg = f"Not sent: Outlook reported {outcome.error_type}. Nothing was saved."
        return {"ok": outcome.status in ("sent", "saved_to_drafts"), "sent": outcome.status == "sent",
                "uncertain": outcome.status == "uncertain",
                "saved_to_drafts": outcome.status == "saved_to_drafts", "sent_at": now.isoformat(timespec="seconds"),
                "account": "Outlook", "from": email.from_account, "action_id": action_id, "item_id": tid,
                "message": msg}

    # -- T0 / T1 --

    async def execute_safe_intent(self, intent_obj: IntentUnion) -> IntentExecutionResult:
        result = await asyncio.to_thread(self._execute_safe_sync, intent_obj)
        self._remember_turn(self._last_user_text, result.summary_text)
        return result

    def _execute_safe_sync(self, intent_obj: IntentUnion) -> IntentExecutionResult:
        now = self._now()
        conn = connect(self.db_path)
        try:
            if isinstance(intent_obj, ReadDeadlinesIntent):
                rows = messages.dedupe_reminder_clones(
                    conn,
                    messages.visible(  # same skip-list rule as /today and /week
                        repo.items_due_between(conn, now, now + timedelta(days=intent_obj.window_days)),
                        load_interests(conn),
                    ),
                    tz=self.settings.tz,
                )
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
                    tr = undo.begin(conn, "effort", {"item_id": iid})
                    repo.set_item_effort(conn, iid, intent_obj.hours)
                    repo.audit(conn, "owner", "effort", {"item_id": iid}, now=now)
                    undo.finish(tr, conn, now=now)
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

            if isinstance(intent_obj, WatchListIntent):
                if intent_obj.stop_id is not None:
                    done = watch_mod.stop(conn, intent_obj.stop_id, now=now)
                    msg = (f"Stopped watch #{intent_obj.stop_id}." if done else
                           f"There is no active watch #{intent_obj.stop_id}.")
                else:
                    msg = watch_mod.describe(conn, self.settings.tz)
                return self._text_result(msg, "watch_list")

            if isinstance(intent_obj, AddReminderIntent):
                return self._text_result(self._add_reminder(conn, intent_obj, now), "add_reminder")

            if isinstance(intent_obj, MailAccuracyIntent):
                return self._text_result(mail_accuracy_text(conn, zh=intent_obj.reply_language == "zh-HK"),
                                         "mail_accuracy")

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
                routine_args = {"time": intent_obj.digest_time, "days": intent_obj.digest_days,
                                "window": intent_obj.window_days, "opps_days": intent_obj.opps_days}
                if any(v is not None for v in routine_args.values()):
                    # same function and audit as /routine; one validated save for all four fields
                    msgs.append(commands.cmd_routine(conn, self.settings, now=now, **routine_args))
                if not msgs:  # nothing to change: show the current routine, like /routine with no options
                    msgs.append(commands.cmd_routine(conn, self.settings, now=now))
                reply = "\n".join(msgs)
                # Keep desktop chat clean: strip Discord slash-command hints from the reply.
                reply_lines = []
                for ln in reply.splitlines():
                    if ln.startswith("Change with `/routine "):
                        reply_lines.append("To change this, just tell me — for example: 'send my digest at 08:00 on weekdays'.")
                    elif ln.startswith("Change with `/interests "):
                        continue
                    else:
                        reply_lines.append(ln)
                reply = "\n".join(reply_lines).strip()
                return IntentExecutionResult(
                    summary_text=reply,
                    card_tool_name="render_preferences_diff",
                    card_payload={"add_keep": intent_obj.add_keep, "add_skip": intent_obj.add_skip,
                                  "remove_terms": intent_obj.remove_terms, "digest_time": intent_obj.digest_time,
                                  "digest_days": intent_obj.digest_days, "window_days": intent_obj.window_days,
                                  "opps_days": intent_obj.opps_days, "message": reply},
                )

            if isinstance(intent_obj, UpdateProfileIntent):
                return self._text_result(self._apply_profile_edits(conn, intent_obj, now), "update_profile")

            if isinstance(intent_obj, PauseAgentIntent):
                msg = (commands.cmd_pause(conn, now=now) if intent_obj.paused
                       else commands.cmd_resume(conn, now=now))
                return self._text_result(msg, "pause" if intent_obj.paused else "resume")

            if isinstance(intent_obj, SetDiscordDetailIntent):
                return self._text_result(commands.cmd_discord_detail(conn, intent_obj.level, now=now), "discord_detail")

            if isinstance(intent_obj, AgentStatusIntent):
                return self._text_result(commands.cmd_status(conn, self.settings), "status")

            if isinstance(intent_obj, ShowDigestIntent):
                # the same text as /digest and /weekly; it does not mark the scheduled send as done
                text = (commands.cmd_weekly(conn, self.settings, now=now, llm=self.llm)
                        if intent_obj.kind == "weekly"
                        else commands.cmd_digest(conn, self.settings, now=now, llm=self.llm))
                return self._text_result(text, f"digest_{intent_obj.kind}")

            if isinstance(intent_obj, (ShowOpportunityIntent, MarkInterestedIntent)):
                oid = resolve_opp_id(conn, intent_obj.opp_id, intent_obj.title_hint)
                if oid is None:
                    return self._text_result(
                        "Which opportunity do you mean? Give its #number from the opportunities list, or its name.",
                        "opportunity")
                if isinstance(intent_obj, ShowOpportunityIntent):
                    return self._text_result(commands.cmd_opp(conn, oid), "opportunity")
                return self._text_result(commands.cmd_interested(conn, oid, now=now), "interested")

            if isinstance(intent_obj, ShowProfileIntent):
                text = (commands.cmd_portfolio(conn) if intent_obj.kind == "portfolio"
                        else commands.cmd_profile(conn))
                return self._text_result(text, intent_obj.kind)

            if isinstance(intent_obj, ShowSkippedIntent):
                return self._text_result(commands.cmd_skipped(conn, self.settings, now=now), "skipped")

            if isinstance(intent_obj, ShowAuditIntent):
                raw = str(intent_obj.item_id or "").strip().lstrip("#")
                # an explicit #number is audited whatever its status (suspicious items are the point)
                iid = int(raw) if raw.isdigit() else self._lead_item(conn, intent_obj.title_hint)
                if iid is None:
                    return self._text_result("Which item should I audit? Give its #number, or its course code and title.",
                                             "audit")
                # provenance in plain words first, then any disagreeing sources, then the hash chain
                return self._text_result(commands.cmd_audit(conn, iid, tz=self.settings.tz), "audit")

            if isinstance(intent_obj, ExplainDecisionIntent):
                return self._explain_decision(conn, intent_obj, now)

            if isinstance(intent_obj, CorrectionIntent):
                return self._correct(conn, intent_obj, now)

            if isinstance(intent_obj, ShowLessonsIntent):
                text = lessons.list_text(conn, intent_obj.reply_language)
                count = len(lessons.list_lessons(conn))
                if intent_obj.about_me:
                    from secretary import memory_view
                    text = memory_view.summary_text(conn, self.settings, intent_obj.reply_language)
                    count = sum(memory_view.counts(memory_view.sections(conn, self.settings)).values())
                minimal = (f"我記住咗 {count} 個教訓。請打開桌面版睇。" if intent_obj.reply_language == "zh-HK"
                           else f"I have {count} lesson(s). Open the desktop app to see them.")
                if intent_obj.about_me:
                    minimal = (f"我記住咗 {count} 樣關於你嘅嘢。請打開桌面版「Memory」頁睇。"
                               if intent_obj.reply_language == "zh-HK" else
                               f"I remember {count} thing(s) about you. Open the Memory page in the desktop app.")
                return IntentExecutionResult(
                    summary_text=text, card_tool_name="render_status_pill",
                    card_payload={"action": "lessons", "message": text, "minimal_message": minimal,
                                  "discord_message": phishing.defang_text(text)})

            if isinstance(intent_obj, ForgetLessonIntent):
                zh = intent_obj.reply_language == "zh-HK"
                if lessons.remove(conn, intent_obj.lesson_id, now=now):
                    from secretary.pipeline.collect import requeue_after_prefs_change
                    requeue_after_prefs_change(conn, now=now, use_model=self.settings.llm_triage)
                    text = (f"好，我忘記咗教訓 #{intent_obj.lesson_id}。想還原就講「undo」。" if zh else
                            f'Done: I forgot lesson #{intent_obj.lesson_id}. Say "undo" to bring it back.')
                else:
                    text = (f"我搵唔到教訓 #{intent_obj.lesson_id}。" if zh else
                            f"I have no active lesson #{intent_obj.lesson_id}.")
                return self._text_result(text, "lessons")

            if isinstance(intent_obj, ResolveConflictIntent):
                return self._text_result(self._resolve_conflict(conn, intent_obj, now), "resolve_conflict")

            if isinstance(intent_obj, CheckMessageIntent):
                return self._text_result(self._check_message(conn, intent_obj), "check_message")

            if isinstance(intent_obj, AskNotesIntent):
                return self._ask_notes(conn, intent_obj)

            if isinstance(intent_obj, ShowTimelineIntent):
                return self._text_result(
                    timeline.timeline_text(conn, self.settings, now=now, days=intent_obj.days), "timeline")

            if isinstance(intent_obj, UndoLastIntent):
                return self._text_result(self._undo_last(conn, now), "undo")

            if isinstance(intent_obj, SaveContactIntent):
                if not is_plain_address(intent_obj.address):
                    msg = "That is not a plain email address, so I did not save it."
                else:
                    repo.save_contact(conn, intent_obj.address, intent_obj.name, now=now)
                    msg = (f"Saved contact {intent_obj.name} <{intent_obj.address}>. You can now say "
                           f"\"email {intent_obj.name} about #12: your question\".")
                return IntentExecutionResult(summary_text=msg, card_tool_name="render_status_pill",
                                             card_payload={"action": "save_contact", "message": msg})

            if isinstance(intent_obj, SavePersonalDetailIntent):
                return self._text_result(self._save_personal_detail(conn, intent_obj, now), "save_personal_detail")

            if isinstance(intent_obj, ShowSettingsIntent):
                text = (settings_edit.describe_one(conn, self.settings, intent_obj.name) if intent_obj.name
                        else settings_edit.describe_settings(conn, self.settings))
                return self._text_result(text, "settings")
            if isinstance(intent_obj, ShowLogsIntent):
                text = logs_view.logs_text(conn, self.settings, intent_obj.scope, now=now, site=intent_obj.site,
                                           days=intent_obj.days)
                return self._text_result(text, "logs")
            if isinstance(intent_obj, ShowGradesIntent):
                return self._text_result(_grades_text(conn, intent_obj.course), "grades")
            if isinstance(intent_obj, ListSitesIntent):
                repo.ensure_default_sites(conn, now=now)
                return self._text_result(site_admin.list_text(conn, self.settings.tz), "sites")
            if isinstance(intent_obj, AddTypedSiteIntent):
                repo.ensure_default_sites(conn, now=now)
                text = site_admin.add_typed(conn, name=intent_obj.name, url=intent_obj.url, now=now)
                return self._text_result(text, "site_add")
            if isinstance(intent_obj, ToggleSiteIntent):
                repo.ensure_default_sites(conn, now=now)
                site = site_admin.find_site(conn, intent_obj.name)
                text = (site_admin.unknown_site_text(conn, intent_obj.name) if site is None
                        else site_admin.set_enabled(conn, site, intent_obj.enabled, now=now))
                return self._text_result(text, "site_enabled")
            if isinstance(intent_obj, (ShowRecipeIntent, TeachSiteIntent, ReplayRecipeIntent)):
                return self._text_result(self._recipe_command(conn, intent_obj, now), "recipe")
            if isinstance(intent_obj, OpenSitesIntent):
                return self._text_result(self._open_sites(conn, intent_obj), "open_sites")
            if isinstance(intent_obj, RunPortalGoalIntent):
                text, offer, signin = self._run_portal_goal_full(conn, intent_obj, now)
                if signin is not None:  # paused for the owner's own sign-in: the sign-in card, then "done"
                    return IntentExecutionResult(summary_text=(text + "\n" + signin_text(signin)).strip(),
                                                 card_tool_name="render_signin_card", card_payload=signin_card(signin))
                return dc_replace(self._text_result(text, "portal_goal"), offer=offer)
            if isinstance(intent_obj, SignInHandbackIntent):
                return self._signin_handback(conn, intent_obj, now)
            if isinstance(intent_obj, SettingsGuideIntent):
                g = intent_obj
                zh = g.reply_language == "zh-HK"
                text = (f"喺 dashboard：Settings → {g.section}。{g.how}" if zh else
                        f"In the dashboard: Settings → {g.section}. {g.how}")
                if g.say:
                    text += (f" 或者喺呢度講：「{g.say}」。" if zh else f" Or say here: \"{g.say}\".")
                return IntentExecutionResult(summary_text=text, card_tool_name="render_settings_link",
                                             card_payload={"section": g.section, "message": text,
                                                           "button": f"Open Settings → {g.section}"})

            if isinstance(intent_obj, ShowBrowserStepIntent):
                zh = intent_obj.reply_language == "zh-HK"
                offer = self.latest_browser_step_offer()
                if offer is None:
                    return self._text_result("冇瀏覽器步驟等緊你批准。" if zh else
                                             "No browser step is waiting for your approval.", "portal_goal")
                return dc_replace(self._text_result("呢張卡就係等緊你嘅一步。" if zh else
                                                    "Here is the step that is waiting for you.", "portal_goal"),
                                  offer=offer)

            if isinstance(intent_obj, GeneralHelpIntent) and intent_obj.topic == "capabilities":
                text = capabilities_text(intent_obj.reply_language)
                # the reply bubble already holds the whole list: the card only says so, so it is not shown twice
                return IntentExecutionResult(summary_text=text, card_tool_name="render_help_card",
                                             card_payload={"message": text, "suggestions": [],
                                                           "same_as_reply": True})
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

    @staticmethod
    def _undo_last(conn: sqlite3.Connection, now: datetime) -> str:
        """'undo that' (T1): the newest undoable change from the last 10 minutes, if the data still matches."""
        uid = undo.latest_undoable(conn, now=now)
        if uid is None:
            return "There is nothing to undo from the last 10 minutes. Open What I did to undo an older change."
        return undo.undo(conn, uid, now=now).message

    # -- sensitive personal details (docs/FORM_FILL_SPEC.md section 3) --

    def open_vault(self) -> Any:
        """The private vault (data/finance.db), or None when this server must not hold personal
        details (public sandbox) or the file cannot be opened."""
        if not self.allow_network:  # False only in the public judge sandbox
            return None
        try:
            return finance_db.connect(self.settings.finance_db_path)
        except Exception:  # noqa: BLE001 - never surface paths or key errors
            return None

    def _save_personal_detail(self, conn: sqlite3.Connection, intent: SavePersonalDetailIntent,
                              now: datetime) -> str:
        """Save one detail the owner typed. The reply and the audit row hold the key and a masked
        value only; an invalid value gets a fixed sentence that does not repeat it."""
        vault = self.open_vault()
        if vault is None:
            return "Personal details are off in the public sandbox." if not self.allow_network else _VAULT_CLOSED
        try:
            masked = finance_db.set_personal_detail(vault, intent.key, intent.value, now)
        except personal_detail.PersonalDetailError as exc:
            return str(exc)
        finally:
            vault.close()
        repo.audit(conn, "owner", "personal_detail", {"key": intent.key}, now=now)
        title = personal_detail.TITLES.get(intent.key, intent.key).lower()
        msg = (f"Saved your {title} as {masked}. It stays in the private vault on this PC; "
               "only the masked form is ever shown.")
        if intent.extra:
            msg += " I took the first detail only; send the others one at a time."
        return msg

    def personal_details_view(self) -> list[dict[str, Any]]:
        """Every key with its masked value (or None). Safe for an API response."""
        vault = self.open_vault()
        saved: dict[str, dict[str, str]] = {}
        if vault is not None:
            try:
                saved = finance_db.masked_personal_details(vault)
            finally:
                vault.close()
        return [{"key": k, "label": personal_detail.TITLES[k], "hint": personal_detail.HINTS[k],
                 "saved": k in saved, "masked": saved[k]["masked"] if k in saved else None,
                 "updated_at": saved[k]["updated_at"] if k in saved else None}
                for k in personal_detail.KEYS]

    def set_personal_detail_value(self, key: str, value: str) -> str:
        """Save from Settings. Returns the masked value; raises PersonalDetailError (fixed text)."""
        vault = self.open_vault()
        if vault is None:
            raise personal_detail.PersonalDetailError(_VAULT_CLOSED)
        now = self._now()
        try:
            masked = finance_db.set_personal_detail(vault, key, value, now)
        finally:
            vault.close()
        conn = connect(self.db_path)
        try:
            repo.audit(conn, "owner", "personal_detail", {"key": key}, now=now)
        finally:
            conn.close()
        return masked

    def delete_personal_detail_value(self, key: str) -> bool:
        vault = self.open_vault()
        if vault is None:
            return False
        now = self._now()
        try:
            gone = finance_db.delete_personal_detail(vault, key)
        finally:
            vault.close()
        if gone:
            conn = connect(self.db_path)
            try:
                repo.audit(conn, "owner", "personal_detail_delete", {"key": key}, now=now)
            finally:
                conn.close()
        return gone

    # -- fill an uploaded PDF form (docs/FORM_FILL_SPEC.md sections 1, 2 and 4) --

    def _form_values(self, conn: sqlite3.Connection) -> dict[str, str]:
        """RAW values by key: the profile table plus the vault. In-process only; callers must never
        return, log or prompt with this dict."""
        profile = repo.get_profile(conn)
        values = {k: str(profile[k]).strip() for k in form_fill.PLAIN_KEYS if str(profile.get(k) or "").strip()}
        vault = self.open_vault()
        if vault is not None:
            try:
                values.update({k: v for k, v in finance_db.get_personal_details(vault).items() if v.strip()})
            except Exception:  # noqa: BLE001 - the sensitive boxes simply stay blank
                pass
            finally:
                vault.close()
        return values

    def stage_form_upload(self, data: bytes, filename: str, broker: ApprovalBroker) -> dict[str, Any]:
        """Analyse an uploaded PDF and, when something can be filled, stage one signed T2 card.

        Raises ValueError (an owner-facing reason) for a file that must be refused. The result holds
        labels and masked values only; the PDF is stored blank and the filled copy is never stored."""
        now = self._now()
        name = form_fill.sanitize_upload_name(filename)
        analysis = form_fill.analyse_pdf(data)
        if analysis.suspicious:
            return {"ok": False, "reason": "suspicious", "message": form_fill.SUSPICIOUS_LINE, "card": None}
        if not analysis.fillable:
            return {"ok": True, "reason": "no_fields", "message": form_fill.checklist_text(analysis),
                    "checklist": analysis.checklist, "secret_warning": bool(analysis.secret_labels), "card": None}
        conn = connect(self.db_path)
        try:
            repo.purge_form_uploads(conn, now=now)
            values = self._form_values(conn)
            plan = form_fill.build_plan(analysis, form_fill.map_fields(analysis, self.llm), values)
            summary = form_fill.public_summary(analysis, plan)
            if not plan.items:
                msg = (f"This form has {analysis.total_fields} fields, but I have none of your saved details "
                       "that fit them. Add them in Settings, Personal details, or tell me in chat "
                       "(for example \"my name is ...\").")
                if plan.blank:
                    msg += "\nLeft blank (you fill these): " + ", ".join(plan.blank[:25])
                if analysis.secret_labels:
                    msg += "\n" + form_fill.SECRET_WARNING
                return {"ok": True, "reason": "nothing_to_fill", "message": msg, "card": None, "summary": summary}
            sha = hashlib.sha256(data).hexdigest()
            form_id = repo.insert_form_upload(conn, sha256=sha, filename=name, pdf=data, now=now)
            proposal = broker.propose(
                action_type="fill_form", target=str(form_id),
                arguments={"sha256": sha, "plan": plan.args(), "values_hash": form_fill.values_hash(plan.items)},
                diff_summary=form_fill.card_text(analysis, plan, model_used=self.llm is not None))
            shown = [(i.label, i.display) for i in plan.items]
            prev = outbound_preview.preview("fill_form", proposal.arguments, self.settings, fields=shown)
            return {
                "ok": True, "reason": "staged", "form_id": form_id, "summary": summary,
                "message": "I staged this form for your approval. Review the card and click Approve to continue.",
                "card": {"tier": "T2", "token_id": proposal.token_id, "signature": proposal.signature,
                         "action_type": proposal.action_type, "target": proposal.target,
                         "arguments": proposal.arguments, "diff_summary": proposal.diff_summary,
                         "preview": prev,
                         "expires_at": proposal.expires_at, "require_diff_ack": proposal.require_diff_ack},
            }
        finally:
            conn.close()

    def _execute_fill_form(self, conn: sqlite3.Connection, tid: int, arguments: dict[str, Any],
                           now: datetime) -> dict[str, Any]:
        """Runs only after a verified, single-use approval. Re-checks the upload, the form and the
        stored details, writes the copy in memory and returns it; it is never stored."""
        def refuse(msg: str) -> dict[str, Any]:
            return {"ok": False, "form_id": tid, "message": msg}

        row = repo.get_form_upload(conn, tid)
        if row is None:
            return refuse("I no longer have that form. Upload it again.")
        if row["sha256"] != arguments.get("sha256"):
            return refuse("The approval does not match this form. Upload it again.")
        if row["status"] != "analysed":
            return refuse("That form was already filled or has expired. Upload it again.")
        if datetime.fromisoformat(row["uploaded_at"]) < now - timedelta(days=repo.FORM_UPLOAD_KEEP_DAYS):
            repo.claim_form_upload(conn, tid, from_status="analysed", to_status="expired")
            return refuse("That upload has expired. Upload it again.")
        pdf = bytes(row["pdf"])
        if hashlib.sha256(pdf).hexdigest() != row["sha256"]:
            return refuse("The stored form no longer matches. Upload it again.")
        try:
            analysis = form_fill.analyse_pdf(pdf)
        except ValueError as exc:
            return refuse(str(exc))
        if analysis.suspicious or not analysis.fillable:
            return refuse("This form can't be filled safely. Nothing was written.")

        by_name = {f.field_name: f for f in analysis.fields}
        values = self._form_values(conn)
        items: list[form_fill.PlanItem] = []
        for entry in arguments.get("plan") or []:
            if not (isinstance(entry, (list, tuple)) and len(entry) == 2):
                return refuse("The approval does not match this form. Upload it again.")
            fname, key = str(entry[0]), str(entry[1])
            ff = by_name.get(fname)
            if ff is None or ff.secret or key not in form_fill.ALLOWED_KEYS:
                return refuse("The approval does not match this form. Upload it again.")
            stored = (values.get(key) or "").strip()
            written = form_fill.format_value(key, stored, ff) if stored else None
            if written is None:
                return refuse(_DETAILS_CHANGED)
            items.append(form_fill.PlanItem(field_name=fname, label=ff.label, key=key, value=written))
        if not items or form_fill.values_hash(items) != arguments.get("values_hash"):
            return refuse(_DETAILS_CHANGED)

        try:
            filled = form_fill.fill_pdf(pdf, {i.field_name: i.value for i in items})
        except Exception:  # noqa: BLE001 - never echo library errors
            return refuse("I could not write into that PDF. Nothing was changed.")
        if not repo.claim_form_upload(conn, tid, from_status="analysed", to_status="filled"):
            return refuse("That form was already filled. Upload it again.")
        token_id = str(arguments.get("approval_token_id") or "")
        action_id = repo.create_action(conn, kind="fill_form", payload={
            "form_id": tid, "sha256": row["sha256"], "approval_token_id": token_id,
            "fields": [{"field": i.field_name, "key": i.key} for i in items],  # names and keys, never values
        }, proposed_at=now)
        repo.decide_action(conn, action_id, "approved", decided_at=now, result=f"filled {len(items)} fields")
        repo.append_audit_chain(conn, run_id=token_id or f"action-{action_id}", node_name="fill_form", tier="T2",
                                status="ok", now=now)
        return {"ok": True, "form_id": tid, "action_id": action_id, "filled_count": len(items),
                "filename": form_fill.output_filename(row["filename"]),
                "pdf_base64": base64.b64encode(filled).decode("ascii"),
                "message": form_fill.FILLED_MESSAGE}

    def _explain_decision(self, conn: sqlite3.Connection, intent: ExplainDecisionIntent,
                          now: datetime) -> IntentExecutionResult:
        """T0: why the agent decided what it did, from stored facts (secretary/explain.py, no model).
        Titles and quotes are untrusted: `message` is for the page (textContent); `discord_message` is defanged;
        `minimal_message` names the rule only (Discord minimal detail)."""
        lang = intent.reply_language
        cands = explain.find_candidates(conn, intent.title_hint, intent.item_id, aspect=intent.aspect)
        zh = lang == "zh-HK"
        if not cands:
            text = explain.not_found_text(lang)
            return self._explain_result(text, text, text)
        if len(cands) > 1:
            head = "我搵到幾個，你指邊個？" if zh else "I found several. Which one do you mean?"
            def line(c: explain.Candidate, safe: bool) -> str:
                label = ("skipped mail" if c[0] == "skipped_mail" else "item") + f" #{c[1]}"
                title = phishing.defang_text(c[2]) if safe else c[2]
                return f"- {label}: “{title}”"
            tail = ("講「點解 skip 咗 #編號」就得。" if zh else 'Say for example "why did you skip #' + str(cands[0][1]) + '".')
            minimal = ("有幾個符合，請打開桌面版揀。" if zh else "Several match. Open the desktop app to choose.")
            return self._explain_result("\n".join([head, *(line(c, False) for c in cands), tail]),
                                        "\n".join([head, *(line(c, True) for c in cands), tail]), minimal)
        e = explain.explain_candidate(conn, cands[0], now=now, tz=self.settings.tz, aspect=intent.aspect)
        if e.target_kind == "not_found" or e.target_id is None:
            text = explain.not_found_text(lang)
            return self._explain_result(text, text, text)
        explain.remember(conn, e.target_kind, e.target_id, now=now)
        return self._explain_result(explain.explanation_text(e, lang=lang, hint=True),
                                    explain.explanation_text(e, lang=lang, safe=True, hint=True),
                                    explain.explanation_text(e, lang=lang, minimal=True))

    def _correct(self, conn: sqlite3.Connection, intent: CorrectionIntent, now: datetime) -> IntentExecutionResult:
        """T1: one correction about one message (secretary/corrections.py). If it makes a lesson worth asking about,
        `offer` carries it and the AG-UI router signs a card; nothing is saved until the owner approves that card."""
        out = corrections.apply(conn, intent, now=now, own=corrections.own_addresses(self.settings, conn))
        offer = None
        if out.offer is not None and out.correction_id is not None:
            lang = intent.reply_language
            offer = {"correction_id": out.correction_id, "arguments": out.offer.args(),
                     "question": out.offer.question(lang), "diff_summary": out.offer.diff_summary(lang)}
        return IntentExecutionResult(
            summary_text=out.message, card_tool_name="render_status_pill",
            card_payload={"action": "correction", "message": out.message, "discord_message": out.discord_message,
                          "minimal_message": out.minimal_message, "correction_id": out.correction_id},
            offer=offer)

    @staticmethod
    def _explain_result(message: str, discord_message: str, minimal_message: str) -> IntentExecutionResult:
        return IntentExecutionResult(summary_text=message, card_tool_name="render_status_pill",
                                     card_payload={"action": "explain", "message": message,
                                                   "discord_message": discord_message,
                                                   "minimal_message": minimal_message})

    def _lead_item(self, conn: sqlite3.Connection, title_hint: str | None) -> int | None:
        """The item a "why is this due ...?" question is about. If several sources disagree about the
        task, the one the agent trusts most (highest authority, then lowest id): the card lists the rest."""
        group = resolve_conflict_group(conn, None, title_hint)
        if group:
            return min(group, key=lambda i: (-(repo.item_provenance(conn, i) or {"authority": 0})["authority"], i))
        return resolve_item_id(conn, None, title_hint)

    def _resolve_conflict(self, conn: sqlite3.Connection, intent: ResolveConflictIntent, now: datetime) -> str:
        """T1. Keep one of the ids that really conflict; the rest become done (never deleted)."""
        tz = self.settings.tz
        base = resolve_conflict_group(conn, intent.item_id, intent.title_hint)
        if not base:
            return "Which deadline do you mean? Give its #number, or its course code and title."
        ids = set(base)
        for i in base:
            ids |= {c.other_item_id for c in deadlines.find_conflicts(conn, i, tz=tz)}
        if len(ids) < 2:
            return "No sources disagree about that item, so there is nothing to choose."
        keep: int | None = None
        if intent.keep_item_id and str(intent.keep_item_id).strip().lstrip("#").isdigit():
            keep = int(str(intent.keep_item_id).strip().lstrip("#"))
            if keep not in ids:
                return "That is not one of the items whose dates disagree. Say \"why\" to see them."
        elif intent.keep_source:
            matches = [i for i in sorted(ids)
                       if (repo.item_provenance(conn, i) or {}).get("source_group") == intent.keep_source]
            if len(matches) != 1:
                return ("I could not tell which date you mean from that. Say \"why\" to see both, "
                        "then \"use #<number>\".")
            keep = matches[0]
        if keep is None:
            return "Which date should I keep? Say \"use the email date\", or \"use #<number>\"."
        return commands.cmd_resolve_conflict(conn, keep, keep, now=now, tz=tz)

    def _resolve_watch(self, parts: dict[str, Any], lang: str) -> IntentUnion | None:
        """The site of "watch <site> for <goal>", found the same way as "open <site> and <goal>" (the owner's Sites,
        PolyU portals by name, or an address he typed). None when it names no site of his."""
        site, goal = parts["site"], parts["goal"]
        found = detect_portal_goal(f"open {site} and find {goal}")
        if found is None:
            found = self._named_site_goal(f"open {site} and find {goal}", lang)
        if found is None:
            return None
        if not isinstance(found, RunPortalGoalIntent):
            return found  # "eStudent is not in your Sites yet": the same answer as a one-off read
        from secretary.collectors import sites as site_profiles

        name = site
        conn = connect(self.db_path)
        try:
            host = site_profiles.host_of(found.url)
            for x in repo.list_sites(conn):
                if x.enabled and site_profiles.host_of(x.start_url) == host:
                    name = x.name
                    break
        finally:
            conn.close()
        return WatchSiteIntent(url=found.url, site_name=name[:60], goal=goal[:300],
                               every_min=watch_mod.clamp_every(parts.get("every")),
                               days=watch_mod.clamp_days(parts.get("days")),
                               reply_language="zh-HK" if lang == "zh-HK" else "en")

    def watch_read(self, w: Any) -> str:
        """One scheduled check of a watch: open its page in Agent Chrome, read with the usual limits, close the tab.
        A step that needs a card ends the run (no card is made: nobody is there to approve it)."""
        if not self.allow_network:
            return "Live browser reads are off here."
        now = self._now()
        conn = connect(self.db_path)
        try:
            allowed_hosts = self._portal_hosts(conn, now)
        finally:
            conn.close()
        if not is_site_url_allowed(w.start_url, allowed_hosts):
            return "This site is no longer in your Sites, so I did not open it."
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        with connect_cdp(self.settings.chrome_cdp_url) as browser:
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            page = ctx.new_page()
            try:
                surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed_hosts, extra_danger=extra_danger,
                                                   sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                surface.goto(w.start_url)
                res = self._drive_portal(page, surface, w.goal, allowed_hosts, max_steps=12)
            finally:
                try:
                    page.close()
                except Exception:  # noqa: BLE001
                    pass
        if res.status == "signed_out":
            return "You are signed out of this site, so I could not check. Sign in once in Agent Chrome."
        return _portal_reply(res, zh=False, card=False)

    def _add_reminder(self, conn: sqlite3.Connection, intent: AddReminderIntent, now: datetime) -> str:
        """Store the owner's own reminder as a deadline (source "You"), so the digest, alerts and Discord show it."""
        zh = intent.reply_language == "zh-HK"
        due, time_known = reminder_due(intent.when_text, now=now, tz=self.settings.tz)
        if due is None:
            return ("我睇唔明幾時。講個日子，例如「提醒我 2027-03-01 續護照」。" if zh else
                    "I couldn't tell which day. Say it with a date, like \"remind me to renew my passport on "
                    "1 March 2027\" or \"remind me on Friday to pay the rent\".")
        if due.astimezone(self.settings.tz).date() < now.astimezone(self.settings.tz).date():
            return "嗰日已經過咗。" if zh else "That day has already passed, so I didn't add it."
        src = repo.upsert_source(conn, "owner", "owner:reminders")
        words = f"{intent.what} ({intent.when_text})"
        raw_id, _new = repo.insert_raw_item(conn, source_id=src, external_id=f"reminder-{secrets.token_hex(6)}",
                                            title=intent.what, body_text=words, url=None, fetched_at=now,
                                            label=getattr(self.settings, "data_label", "real"))
        iid = repo.insert_item(conn, raw_id, ItemRow(type="deadline", title=intent.what[:120], evidence_quote=words,
                                                     due_at=due, time_known=time_known), now=now)
        repo.audit(conn, "owner", "reminder_added", {"item_id": iid}, now=now)
        day = due.astimezone(self.settings.tz)
        when = f"{day:%a} {day.day} {day:%b %Y}" + (f" {day:%H:%M}" if time_known else "")  # no %-d on Windows
        if zh:
            return f"加咗提醒 #{iid}：{intent.what}，{when}。會同其他死線一齊提你；做完講「done #{iid}」。"
        return (f"Added reminder #{iid}: {intent.what}, due {when}. It shows with your deadlines and alerts "
                f"(Discord too); say \"done #{iid}\" when it's done.")

    @staticmethod
    def _text_result(text: str, action: str) -> IntentExecutionResult:
        """A ready-made text answer (the same text the slash command sends)."""
        return IntentExecutionResult(summary_text=text, card_tool_name="render_status_pill",
                                     card_payload={"action": action, "message": text})

    def _apply_profile_edits(self, conn: sqlite3.Connection, intent: UpdateProfileIntent, now: datetime) -> str:
        """Validate every edit first, then write all (or none). The audit row names the fields only."""
        try:
            edits = [profile_edit.normalize(profile_edit.Edit(e.field, e.value, e.add), None, email_ok=is_plain_address)
                     for e in (intent, *intent.more)]
        except profile_edit.ProfileEditError as exc:
            return str(exc)
        current = repo.get_profile(conn)
        updates: dict[str, str] = {}
        for e in edits:
            updates[e.field] = (profile_edit.merge_interests(current.get("interests", ""), e.value, e.add)
                                if e.field == "interests" else e.value)
        trs = {field: undo.begin(conn, "profile_edit", {"field": field}) for field in updates}
        repo.set_profile(conn, updates)
        rescore_all(conn)
        for field in updates:
            repo.audit(conn, "owner", "profile", {"field": field}, now=now)
            undo.finish(trs[field], conn, now=now)
        saved = ", ".join(f"{k} = {v}" for k, v in updates.items())
        return f"Saved: {saved}. Opportunity fit scores updated."

    def _ask_notes(self, conn: sqlite3.Connection, intent: AskNotesIntent) -> IntentExecutionResult:
        """Answer from the notes index: passages found by code, an answer only if the model's text is grounded
        in the passages it cites (pipeline/notes_answer.py). Locations are file names relative to the notes
        folder, never absolute paths."""
        reply = notes_answer.ask_notes(conn, self.settings.notes_dir is not None, self.llm, intent.question)
        if self.settings.notes_dir is None or getattr(reply, "status", "") == "not_configured":
            self._note_session_skipped("Notes check skipped (no notes folder is set up).")
            self._note_session_waiting("Set up NOTES_DIR in .env if you want your notes checked.")
        return IntentExecutionResult(
            summary_text=reply.message, card_tool_name="render_notes_card",
            card_payload={"question": intent.question, "status": reply.status, "answer": reply.answer,
                          "passages": reply.passages, "reason": reply.reason},
            state_snapshot={"note_passages": len(reply.passages)})

    def notes_locations_text(self, question: str) -> str:
        """Discord with NOTES_IN_DISCORD=true: file name and location only. No snippet, no answer, no model."""
        conn = connect(self.db_path)
        try:
            if self.settings.notes_dir is None:
                return notes_answer.NOT_SET_UP
            found = notes_cortex.search_passages(conn, question, notes_answer.TOP_K)
        finally:
            conn.close()
        if not found:
            return notes_answer.NOTHING_FOUND
        lines = ["Matches in your notes (open the desktop app to read them):"]
        lines += [f"\u2022 {messages.esc(p.file_name)} \u2014 {p.location}" for p in found]
        return "\n".join(lines)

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
        tr = undo.begin(conn, "study_block_status", {"block_id": block_id})
        if not repo.set_study_block_status(conn, block_id, intent.status, now=now):
            return f"Study block #{block_id} is already {row['status']}."
        undo.finish(tr, conn, now=now)
        label = (f"[{row['course']}] " if row["course"] else "") + row["title"]
        if intent.status == "done":
            return f"Nice. Block #{block_id} ({label}) is done."
        return f"Skipped block #{block_id} ({label}). Say \"plan my week\" to fit the time back in."

    # -- T2, after a verified approval token --

    def _execute_watch(self, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Store an approved watch. The card was signed over the page, the question, how often and how long."""
        now = self._now()
        conn = connect(self.db_path)
        try:
            url = str(arguments.get("url") or "")
            if not is_site_url_allowed(url, self._portal_hosts(conn, now)):
                return {"ok": False, "message": "That site is no longer in your Sites, so nothing was set up."}
            try:
                wid = watch_mod.add(conn, site_name=str(arguments.get("site_name") or "site"), start_url=url,
                                    goal=str(arguments.get("goal") or ""),
                                    every_min=int(arguments.get("every_min") or 30),
                                    days=int(arguments.get("days") or 7), now=now)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            from secretary.bot import process as bot_process

            runner = ("The Discord bot checks it and messages you." if bot_process.status(self.settings)["running"]
                      else "The dashboard checks it while it is open; start the Discord bot (Settings -> Discord "
                           "bot) to get a message on your phone.")
            return {"ok": True, "watch_id": wid,
                    "message": f"Watching #{wid}: {arguments.get('site_name')} every {arguments.get('every_min')} "
                               f"minutes for {arguments.get('days')} days. {runner} The first check runs within "
                               "5 minutes."}
        finally:
            conn.close()

    async def execute_approved_t2(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_t2_sync, action_type, target, arguments)

    def _execute_t2_sync(self, action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Acts on the signed `target` id only; arguments add wording, never pick the item."""
        if action_type == "browser_step":  # its target is a pending step id, kept in memory
            return self._execute_browser_step(str(target), arguments)
        if action_type == "agent_loop_step":  # its target is a paused agent-loop task id, kept in memory
            return self._execute_agent_loop_step(str(target), arguments)
        if action_type == "forget_data":  # its target is "scope:key", not a bare id
            conn = connect(self.db_path)
            try:
                return self._execute_forget(conn, str(target), arguments, self._now())
            finally:
                conn.close()
        if action_type in ("change_setting", "add_site", "edit_site", "remove_site", "save_recipe",
                           "delete_recipe"):  # "setting:key" / "site:id"
            conn = connect(self.db_path)
            try:
                return self._execute_admin(conn, action_type, str(target), arguments, self._now())
            finally:
                conn.close()
        if action_type == "watch_site":  # "watch-<hash>": the card names the page and the question
            return self._execute_watch(str(target), arguments)
        if not str(target).isdigit():
            return {"ok": False, "message": "Approval target is not a stored id."}
        tid = int(target)
        now = self._now()
        conn = connect(self.db_path)
        try:
            if action_type == "save_lesson":  # the card was signed over {kind, value}; save recomputes and compares
                ok, lid, msg = lessons.save(conn, tid, str(arguments.get("kind") or ""), str(arguments.get("value") or ""),
                                            now=now, own_addresses=corrections.own_addresses(self.settings, conn))
                if ok:
                    from secretary.pipeline.collect import requeue_after_prefs_change
                    requeue_after_prefs_change(conn, now=now, use_model=self.settings.llm_triage)
                return {"ok": ok, "lesson_id": lid, "correction_id": tid, "message": msg}

            if action_type == "archive_mail":
                src = self._archive_source(conn, tid)
                if src is None or src["message_id"] != str(arguments.get("message_id") or ""):
                    return {"ok": False, "message": "That mail changed since the card was shown, so nothing was done."}
                from secretary import secret_store
                from secretary.collectors import gmail as gmail_mod

                accounts = secret_store.mail_accounts(self.settings)
                if not 0 <= src["account"] < len(accounts):
                    return {"ok": False, "message": "The Gmail this mail came from is no longer set up, so nothing "
                                                    "was done (Settings -> Mail account)."}
                address, app_password = accounts[src["account"]]
                ok, msg = gmail_mod.archive_message(address, app_password, src["message_id"])
                repo.audit(conn, "owner", "gmail_archived" if ok else "gmail_archive_failed", {"item_id": tid},
                           now=now)
                return {"ok": ok, "item_id": tid, "message": msg}

            if action_type == "stage_draft":
                draft = commands.cmd_draft(conn, tid, now=now, tz=self.settings.tz)
                question = str(arguments.get("question") or "").strip()
                if question and _DRAFT_PLACEHOLDER in draft:
                    draft = draft.replace(_DRAFT_PLACEHOLDER, question.replace("```", "'''"))
                return {"ok": draft.startswith("✉️"), "item_id": tid, "draft": draft, "sent": False}

            if action_type == "send_email":
                return self._execute_send(conn, tid, arguments, now)

            if action_type == "fill_form":
                return self._execute_fill_form(conn, tid, arguments, now)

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
