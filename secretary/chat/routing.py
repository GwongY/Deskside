"""Words to intents: the keyword router, the flat model schema and the rules about what a message asks for.

Pure functions over the owner's own words and the stored rows; nothing here acts."""
from __future__ import annotations

import math
import re
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from secretary.bot import messages
from secretary.chat import profile_edit
from secretary.chat.admin_intents import detect_admin_request
from secretary.chat.intents import (
    AppHelpIntent, CalendarIntent, SettingWordsIntent,
    AgentStatusIntent, AskNotesIntent, CheckMessageIntent, ComplianceReportIntent, ExplainDecisionIntent,
    ExportCalendarIntent, FinanceSummaryIntent, FriendMessageIntent, GeneralHelpIntent, IntentEnvelope, IntentUnion,
    ListOpportunitiesIntent, ListSitesIntent, MarkDoneIntent, MarkInterestedIntent, PauseAgentIntent,
    PlanStudyIntent, ProfileEdit, ProhibitedT3Intent, ReadDeadlinesIntent, ResolveConflictIntent,
    ScoutOpportunityIntent, SearchMemoryIntent, SendEmailIntent, SetFriendRuleIntent, ShowAuditIntent, ShowDigestIntent,
    ShowGradesIntent, ShowLogsIntent, ShowOpportunityIntent, ShowProfileIntent, ShowSettingsIntent,
    ShowSkippedIntent, ShowTimelineIntent, SignInHandbackIntent, SnoozeItemIntent, StageDraftIntent,
    UpdatePreferencesIntent, UpdateProfileIntent, detect_ask_notes, detect_check_message_request,
    detect_forget_request, detect_send_request, detect_signin_handback, detect_timeline_request,
    normalize_day_string, valid_window_days, zh_day_string,
)
from secretary.chat.smalltalk import greeting_reply
from secretary.chat.suggest import did_you_mean, suggest_prompts
from secretary.collectors.sites import SiteError
from secretary.email_address import EMAIL_RE
from secretary.pipeline import deadlines
from secretary.store import repo

_COURSE_RE = re.compile(r"\b([A-Z]{2,5}\s?\d{3,4}[A-Z]?)\b", re.IGNORECASE)
_NUM_ID_RE = re.compile(r"#(\d+)\b")
_ZH_RE = re.compile(r"[一-鿿]")
_T3_DEFAULT_ALTERNATIVES: dict[str, str] = {
    "credential_login": (
        "For security, I never type passwords or sign in for you. "
        "Say \"let me sign in\" or \"open sign in for <site>\" and I will open the sign-in page "
        "in Agent Chrome so you can sign in yourself, then reply \"done\"."
    ),
    "bank_payment_or_transfer": (
        "Finance Vault is read-only — I never make payments or transfers. "
        "I can export a bill reminder or draft a note for you instead."
    ),
    "portal_submission": (
        "Direct form or portal submission is turned off. "
        "I can prepare a checklist or calendar reminder instead."
    ),
    "delete_external_data": (
        "Deleting external emails or portal data is turned off."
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
    "en": ("Open Settings and press 'Open the setup guide'. It sets up the AI with one download, opens your sign-in "
           "sign-in pages (you sign in yourself), then does a first check. You can skip any step."),
    "zh-HK": ("去 Settings 撳「Open the setup guide」。佢會一次過下載好 AI、打開你電郵同網站嘅登入頁（由你自己登入），"
              "然後做第一次檢查。每一步都可以跳過。")}
_NO_AI_YET = {
    "en": ("The AI is not set up on this PC yet, so I only understand simple requests such as 'What's due this week?'. "
           "Open Settings and press 'Open the setup guide' to add it."),
    "zh-HK": "呢部電腦未設定 AI，所以我暫時只明簡單問題，例如「今個禮拜有咩要交？」。去 Settings 撳「Open the setup guide」就可以加返。"}
_ID_LOOKS_LIKE = "That looks like an ID number. Say 'my HKID is …' to save it, or remove it."
_VAULT_CLOSED = "I could not open the private vault on this PC, so nothing was saved."
_DETAILS_CHANGED = "Your details changed since the card; upload it again."
_VCODE_REFUSAL = {
    "en": (
        "I don't have access to verification codes in chat, so I can't read, forward, or send them. "
        "Verification codes stay separate from chat and the AI model — check the verification code card "
        "at the top of the app and copy or enter it yourself."
    ),
    "zh-HK": (
        "對話助手無權存取驗證碼，亦唔可以幫你讀取、轉寄或發送驗證碼。"
        "驗證碼同對話及 AI 模型完全隔離——請直接喺應用程式頂部嘅驗證碼卡查看，並由你自己複製或輸入。"
    ),
}

_IntentName = Literal[
    "read_deadlines", "calendar", "app_setting", "app_help", "small_talk", "search_memory", "list_opportunities", "plan_study", "finance_summary",
    "compliance_report", "general_help", "mark_done", "snooze_item", "update_preferences",
    "export_calendar", "stage_draft", "scout_opportunity", "send_email", "prohibited_t3",
    "pause_agent", "agent_status", "show_digest", "show_opportunity", "mark_interested",
    "show_profile", "show_skipped", "show_audit", "update_profile", "resolve_conflict", "show_timeline",
    "check_message", "ask_notes", "explain_decision", "show_settings", "show_logs", "show_grades", "list_sites",
    "sign_in_handback", "health_question", "verification_code", "friend_message", "friend_rule",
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
    life_kind: Literal["bill", "renewal", "appointment", "pickup"] | None = None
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
    friend_name: str | None = None
    friend_target: Literal["human", "ai"] = "human"
    friend_message_body: str | None = Field(
        default=None,
        description="Only the message text to send to the friend; omit instructions to the assistant such as showing a preview first.",
    )
    friend_topic: Literal[
        "free_times", "relay", "plans", "competitions", "interests", "course_deadlines",
        "courses", "grades", "study_plan", "profile", "notes",
    ] | None = None
    friend_decision: Literal["share", "ask", "never"] | None = None
    friend_sharing_note: str | None = None
    attempted_t3_action: Literal[
        "bank_payment_or_transfer", "portal_submission", "credential_login", "delete_external_data",
    ] = "portal_submission"

    def to_envelope(self, raw_text: str) -> IntentEnvelope:
        """Strict validation happens here: any out-of-range field raises (caller falls back)."""
        parsed: IntentUnion
        hint = self.title_hint or self.query
        if self.intent == "read_deadlines":
            parsed = ReadDeadlinesIntent(window_days=self.window_days, course_code=self.course_code,
                                         only_moved=self.only_moved, only_urgent_48h=self.only_urgent_48h,
                                         life_kind=self.life_kind)
        elif self.intent == "calendar":
            parsed = CalendarIntent(text=raw_text[:600])
        elif self.intent == "app_setting":
            parsed = SettingWordsIntent(text=raw_text[:600])
        elif self.intent == "app_help":
            parsed = AppHelpIntent(text=raw_text[:600])
        elif self.intent == "small_talk":
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=self.reply_language, topic="small_talk"),
                                  reply_language=self.reply_language, confidence=1.0)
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
        elif self.intent == "health_question":
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=self.reply_language, topic="health"),
                reply_language=self.reply_language,
                confidence=1.0,
            )
        elif self.intent == "verification_code":
            return IntentEnvelope(
                parsed=GeneralHelpIntent(
                    reply_language=self.reply_language,
                    clarification_prompt=_VCODE_REFUSAL[self.reply_language],
                ),
                reply_language=self.reply_language,
                confidence=1.0,
            )
        elif self.intent == "friend_message":
            from secretary.friends.phrases import _strip_preview_cue

            fname = (self.friend_name or "").strip()[:80]
            raw_body = (self.friend_message_body or "").strip()[:4000]
            body, _ = _strip_preview_cue(raw_body)
            if fname and body:
                return IntentEnvelope(
                    parsed=FriendMessageIntent(
                        friend_name=fname,
                        target=self.friend_target,
                        message_body=body,
                        reply_language=self.reply_language,
                    ),
                    reply_language=self.reply_language,
                    confidence=1.0,
                )
            if not fname and not body:  # "how do I add a friend?": about the app, not a message to someone
                return IntentEnvelope(parsed=AppHelpIntent(text=raw_text[:600]), reply_language=self.reply_language, confidence=1.0)
            prompt = (
                "請講明你想傳畀邊位朋友，同埋想傳嘅訊息內容。"
                if _ZH_RE.search(raw_text)
                else "Tell me which friend to message and what you want to say."
            )
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=self.reply_language, clarification_prompt=prompt),
                reply_language=self.reply_language,
                confidence=1.0,
            )
        elif self.intent == "friend_rule":
            fname = (self.friend_name or "").strip()[:80]
            note = (self.friend_sharing_note or "").strip()[:400] or None
            has_rule = bool(self.friend_topic and self.friend_decision)
            if fname and (has_rule or note):
                return IntentEnvelope(
                    parsed=SetFriendRuleIntent(
                        friend_name=fname,
                        topic=self.friend_topic if has_rule else None,
                        decision=self.friend_decision if has_rule else None,
                        sharing_note=note,
                        reply_language=self.reply_language,
                    ),
                    reply_language=self.reply_language,
                    confidence=1.0,
                )
            prompt = (
                "請講明朋友名，同埋要改嘅主題／設定（share／ask／never）或者自訂分享規則。"
                if self.reply_language == "zh-HK"
                else "Tell me the friend's name and the topic/choice (share, ask, or never) or custom sharing note."
            )
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=self.reply_language, clarification_prompt=prompt),
                reply_language=self.reply_language,
                confidence=1.0,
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
    if _has(low, "calendar", "日曆", "行事曆", "行程") and not _has(low, "export", "add", "ics", "匯出", "加", "put"):
        return env(CalendarIntent(text=text[:600]))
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
_LOOP_STOP_WORDS = ("stop", "cancel", "停", "取消")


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
