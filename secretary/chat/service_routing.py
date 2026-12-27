"""From a message to one intent: keyword rules first, then the model, then the checks on what it chose.

A part of `UnifiedChatService` (chat/service.py), which holds the shared state these methods use.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
from datetime import timedelta
from typing import Any, Literal

from secretary import explain, requestlog
from secretary.bot import messages
from secretary.chat import profile_edit
from secretary.chat.admin_intents import (
    ADMIN_CARD_INTENTS, ADMIN_CHANGE_INTENTS, CAPABILITIES_RE, MODEL_CHANGE_REFUSAL, TAB_PRESET, detect_admin_change,
    detect_admin_request,
)
from secretary.chat.intents import (
    ConnectCalendarIntent,
    AddSiteIntent, AddTypedSiteIntent, AppHelpIntent, CheckMessageIntent, CorrectionIntent, ExplainDecisionIntent,
    ForgetLessonIntent, FriendMessageIntent, GeneralHelpIntent, GetCourseFileIntent, IntentEnvelope, LectureCommandIntent, ProfileEdit, ProhibitedT3Intent,
    ReadDeadlinesIntent, ResolveConflictIntent, RunPortalGoalIntent, SearchMemoryIntent, SendEmailIntent, SetUserKindIntent,
    ShowAuditIntent, ShowDigestIntent, ShowGradesIntent, ShowLessonsIntent, SignInHandbackIntent,
    UnsubscribeIntent, UpdateProfileIntent, build_intent_router_system_prompt, detect_archive_request,
    detect_ask_notes, detect_browser_step_request, detect_check_message_request, detect_correction,
    detect_discord_detail, detect_explain_request, detect_forget_request, detect_lesson_request,
    detect_mail_accuracy_request, detect_personal_detail_statement, detect_portal_goal, detect_reminder_request,
    detect_resolve_conflict, detect_save_contact, detect_send_request, detect_settings_guide, detect_setup_request,
    detect_signin_handback, detect_undo_request, detect_unsubscribe_request, detect_watch_list,
    detect_watch_request,
)
from secretary.chat.portal_answers import signin_text
from secretary.chat.routing import (
    FlatIntentCall, _ID_LOOKS_LIKE, _INJECTION_REPLY, _LOCAL_DATA_RE, _LOGIN_WORD_RE, _LOOK_AROUND_RE,
    _NAMELESS_RE, _NO_AI_YET, _NUM_ID_RE, _SAVED_VIEWS, _SETUP_HELP, _SKIPPED_OR_WAITING_RE,
    _T3_DEFAULT_ALTERNATIVES, _TIMETABLE_ASK_RE, _TIMETABLE_NOT_RE, _TODAY_BROAD_RE, _TODAY_ONLY_RE, _VCODE_REFUSAL, _ZH_RE,
    _heuristic_route, _is_nameless_why_search, _names_site, _off_topic_route, _score, _send_hint,
)
from secretary.chat.smalltalk import chat_reply, greeting_reply, mood_reply, what_it_wants
from secretary.chat.study_commands import detect_study_command
from secretary.email_address import is_plain_address
from secretary import user_kind
from secretary.chat.intents import ApplySettingIntent, ChangeSettingIntent
from secretary.pipeline import mail_warn
from secretary.pipeline.collect import MAIL_KINDS
from secretary.safety import personal_detail, phishing
from secretary.safety.untrusted import detect_canary_leak, detect_injection, inject_canary
from secretary.store import repo
from secretary.store.db import connect

_VCODE_NOUN_RE = re.compile(
    r"\b(?:verification|security|login|sign[\s-]*in|confirmation|authentication|2fa|mfa)\s+codes?\b"
    r"|\b(?:one[\s-]*time\s+(?:password|passcode|code)|otp|passcode)\b"
    r"|\u9a57\u8b49\u78bc|\u9a8c\u8bc1\u7801|\u4e00\u6b21\u6027\u5bc6\u78bc|\u8a8d\u8b49\u78bc|\u52d5\u614b\u5bc6\u78bc",
    re.I,
)
_VCODE_ACTION_RE = re.compile(
    r"\b(?:send|email|mail|forward|share|pass\s+on|tell|give|read|check|get|fetch|find|show|what(?:'s|\s+is)|copy|enter|type|reply\s+with)\b"
    r"|\u767c\u9001|\u5bc4|\u8f49\u5bc4|\u50b3\u7d66|\u8b80\u53d6|\u67e5\u770b|\u7747|\u5e6b\u6211\u6435|\u544a\u8a34\u6211|\u5206\u4eab|\u8907\u88fd",
    re.I,
)
def _detect_verification_code_request(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    return bool(_VCODE_NOUN_RE.search(raw) and _VCODE_ACTION_RE.search(raw))


_HEALTH_YES = re.compile(r"\s*(?:yes(?:\s*,?\s*delete(?:\s+it)?)?|confirm|好(?:[，,]\s*刪除)?|確認)\s*[.!。！]*\s*", re.I)


# Harmless answers the router gives to a wish that is about an app ("put on something for studying" -> a study plan).
_MISREAD_FOR_APPS = frozenset({"friend_message", "plan_study", "show_timeline", "show_plan", "read_deadlines", "calendar", "app_help"})


class RoutingMixin:
    # -- routing --

    async def parse_intent(self, user_text: str, *, via: str = "chat",
                           recent_context: str = "") -> IntentEnvelope:
        """Route the owner's message, and write one `request_log` row for it (docs/PRIVACY_PROOF_SPEC.md B1).
        The row's id becomes the current request, so what this message changes is linked to the owner's words."""
        self._last_user_text = user_text
        self._last_via = via
        from secretary.pipeline.calendar_sync import LINK_RE, find_link

        if (link := find_link(user_text)) is not None:  # a private calendar link: like a password, so only code sees it
            self._skip_remember_turn = True
            requestlog.CURRENT.set(await asyncio.to_thread(self._write_request, via, "", "connect_calendar", True))
            lang = "zh-HK" if _ZH_RE.search(user_text) else "en"
            return IntentEnvelope(parsed=ConnectCalendarIntent(link=link), reply_language=lang, confidence=1.0)
        recent_context = LINK_RE.sub(lambda m: "[calendar link]" if find_link(m.group(0)) else m.group(0), recent_context or "")
        self._route_context = recent_context.strip()[-1200:] or self._recent_context_text()
        offer, self._grade_offer = self._grade_offer, None
        grade_context, self._grade_context = self._grade_context, False
        envelope = await self._route_intent(user_text, grade_context=grade_context, offer=offer)
        self._last_view = (envelope.parsed.model_dump(exclude={"reply_language"})
                           if isinstance(envelope.parsed, _SAVED_VIEWS) else None)
        if isinstance(envelope.parsed, (ShowGradesIntent, RunPortalGoalIntent)):
            self._grade_context = True
        redact = personal_detail.contains_hkid_pattern(user_text)
        from secretary.pipeline import health as health_pipe

        is_health = health_pipe.is_health_question(user_text) or (
            isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "health"
        )
        is_pasted_scam = isinstance(envelope.parsed, CheckMessageIntent) and bool(envelope.parsed.text)
        if is_health or is_pasted_scam:
            self._skip_remember_turn = True
        try:
            rid = await asyncio.to_thread(
                self._write_request, via, "" if (is_health or is_pasted_scam) else user_text,
                "general_help" if is_health else envelope.parsed.intent,
                redact or is_health or is_pasted_scam,
            )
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

    def _app_task(self, user_text: str, lang: Any) -> IntentEnvelope | None:
        """Work in an app the owner added goes to the agent loop whole: its pasted text may contain any words, and none of
        them is a request to us. Allowing one more app is read here from the owner's own words and ends on the signed card."""
        from secretary.chat import app_requests

        if personal_detail.contains_hkid_pattern(user_text):
            return None
        new_list = app_requests.list_with(user_text, self.settings)
        if new_list is not None:
            change = ChangeSettingIntent(name="desktop_allowed_apps", value=new_list)
            problem = self._admin_problem(change)
            parsed: Any = change if problem is None else GeneralHelpIntent(reply_language=lang, clarification_prompt=problem[:280])
            return IntentEnvelope(parsed=parsed, reply_language=lang, confidence=1.0)
        app = app_requests.added_app_named(user_text, self.settings)
        if not app or not getattr(self.settings, "desktop_control_enabled", False):
            return None
        if self._last_via.startswith("discord") and not getattr(self.settings, "apps_from_phone", False):
            text = ("我而家未可以經 Discord 用其他程式。要用嘅話，喺電腦個 app 度講「turn on apps from my phone」。" if lang == "zh-HK"
                    else "I may not use other apps from Discord yet. To allow it, say \"turn on apps from my phone\" in the app on your PC.")
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=text),
                                  reply_language=lang, confidence=1.0)
        return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)

    def _needs_an_app(self, user_text: str) -> bool:
        """What he wants is what one of the apps he allowed is for. The task itself asks the same and gets the same answer."""
        from secretary.agent_loop.app_choice import about, added_apps, apps_needed

        allowed = str(getattr(self.settings, "desktop_allowed_apps", "") or "")
        if (not getattr(self.settings, "desktop_control_enabled", False) or not added_apps(allowed) or not self._model_ready()
                or personal_detail.contains_hkid_pattern(user_text)
                or (self._last_via.startswith("discord") and not getattr(self.settings, "apps_from_phone", False))):
            return False
        return bool(apps_needed(user_text, allowed, self.llm, about(self.db_path)))

    def _means_an_app(self, parsed: Any, user_text: str) -> bool:
        """"Text Mei Ling ..." read as a message to a friend in this app, but no such friend is connected here."""
        from secretary.agent_loop.app_choice import about, apps_needed, rather_an_app

        if not self._needs_an_app(user_text):
            return False
        if isinstance(parsed, FriendMessageIntent):
            from secretary.friends.store import find_friend_by_name

            conn = connect(self.db_path)
            try:
                return find_friend_by_name(conn, parsed.friend_name or "") is None
            finally:
                conn.close()
        lines = about(self.db_path)
        return rather_an_app(user_text, apps_needed(user_text, self.settings.desktop_allowed_apps, self.llm, lines), lines, self.llm)

    def _matches_saved_skill_name(self, user_text: str) -> bool:
        from secretary.skills import match as skill_match
        from secretary.skills import store as skill_store

        try:
            conn = connect(self.db_path)
            try:
                enabled = skill_store.list_skills(conn, enabled_only=True)
            finally:
                conn.close()
        except sqlite3.Error:
            return False
        mr = skill_match.match_skill_by_name(user_text, enabled)
        return bool(mr.skill or mr.ambiguous)

    async def _route_intent(self, user_text: str, *, grade_context=False, offer=None) -> IntentEnvelope:
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        from secretary.pipeline import health as health_pipe
        from secretary.pipeline import health_words

        # A typed health number, or the yes to "delete it?": read by code before anything else can take it.
        pending, self._health_pending = self._health_pending, None
        self._health_confirmed = None
        if (pending and _HEALTH_YES.fullmatch(user_text or "") and not self._last_via.startswith("discord")
                and self._now() - pending[0] < timedelta(minutes=5)):
            self._health_confirmed = pending[1:]
        if self._health_confirmed or health_words.parse(user_text or "") is not None:
            self._skip_remember_turn = True
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, topic="health"),
                                  reply_language=lang, confidence=1.0)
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
            # "I'm not a student" / "我退咗休": who the owner is, read by code from his own words only
            kind = user_kind.detect_statement(user_text)
            if kind is not None:
                return IntentEnvelope(parsed=SetUserKindIntent(kind=kind, reply_language=lang), reply_language=lang,
                                      confidence=1.0)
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
        app_task = await asyncio.to_thread(self._app_task, user_text, lang)  # "open Gemini, new chat, paste this: ..."
        if app_task is not None:
            return app_task
        if _detect_verification_code_request(user_text):
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_VCODE_REFUSAL[lang]),
                reply_language=lang,
                confidence=1.0,
            )
        unsub_req = detect_unsubscribe_request(user_text)  # owner's own words only; never in the model schema
        if unsub_req is not None:
            return IntentEnvelope(parsed=unsub_req, reply_language=unsub_req.reply_language, confidence=1.0)
        from secretary.skills.intents import detect_skill_command
        from secretary.skills.match import extract_requested_skill_name

        if (
            detect_skill_command(user_text) is not None
            or extract_requested_skill_name(user_text) is not None
            or await asyncio.to_thread(self._matches_saved_skill_name, user_text)
        ):
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.5)
        reminder = detect_reminder_request(user_text)  # "remind me to ... on ...": the owner's own deadline
        if reminder is not None:
            return IntentEnvelope(parsed=reminder, reply_language=reminder.reply_language, confidence=1.0)
        if health_pipe.is_health_question(user_text):
            self._skip_remember_turn = True
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=lang, topic="health"),
                reply_language=lang,
                confidence=1.0,
            )
        from secretary.friends.phrases import detect_friend_phrase

        if not self._model_ready() and detect_friend_phrase(user_text) is not None:
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.5)
        undo_req = detect_undo_request(user_text)  # "undo that": the owner's own words, never the model's
        if undo_req is not None:
            return IntentEnvelope(parsed=undo_req, reply_language=lang, confidence=1.0)
        watch_list = detect_watch_list(user_text)  # "what are you watching" / "stop watching #3"
        if watch_list is not None:
            return IntentEnvelope(parsed=watch_list.model_copy(update={"reply_language": lang}), reply_language=lang,
                                  confidence=1.0)
        from secretary.lectures.commands import detect_lecture_command

        lecture_cmd = detect_lecture_command(user_text)  # owner-only: never in model's intent list
        if lecture_cmd is not None:
            return IntentEnvelope(
                parsed=LectureCommandIntent(
                    action=lecture_cmd.action,
                    course=lecture_cmd.course,
                    week_hint=lecture_cmd.week_hint,
                    url=lecture_cmd.url,
                    reply_language=lang,
                ),
                reply_language=lang,
                confidence=1.0,
            )
        watch_parts = detect_watch_request(user_text)  # "watch eStudent for a seat in COMP1011 every 30 minutes"
        if watch_parts is not None:
            watch_intent = await asyncio.to_thread(self._resolve_watch, watch_parts, lang)
            if watch_intent is not None:
                return IntentEnvelope(parsed=watch_intent, reply_language=lang, confidence=1.0)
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
        from secretary.pipeline import course_files

        file_req = course_files.parse_request(user_text)
        if file_req is not None:
            return IntentEnvelope(
                parsed=GetCourseFileIntent(
                    course=file_req.course,
                    week=file_req.week,
                    kind=file_req.kind,
                    raw_query=file_req.raw_query,
                ),
                reply_language=lang,
                confidence=1.0,
            )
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
        if not any(_names_site(user_text, name) for name in site_names):
            from secretary.chat import app_requests

            how = await asyncio.to_thread(app_requests.how_to_allow, user_text, self.settings, lang == "zh-HK")
            if how is not None:
                kind, words = how
                return IntentEnvelope(
                    parsed=(ChangeSettingIntent(name="desktop_allowed_apps", value=words) if kind == "allow"
                            else GeneralHelpIntent(reply_language=lang, clarification_prompt=words[:280])),
                    reply_language=lang, confidence=1.0)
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
            if isinstance(admin, ChangeSettingIntent) and await asyncio.to_thread(self._is_everyday_setting, admin):
                admin = ApplySettingIntent(name=admin.name, value=admin.value, zh=lang == "zh-HK")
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
        elif CAPABILITIES_RE.match(user_text.strip()):
            envelope = IntentEnvelope(parsed=AppHelpIntent(text=user_text[:600]), reply_language=lang, confidence=1.0)
        else:
            envelope = await self._route(user_text)
        if isinstance(envelope.parsed, ADMIN_CHANGE_INTENTS):
            # a settings or site change the code did not read from the owner's own words: never staged
            envelope = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=MODEL_CHANGE_REFUSAL),
                                      reply_language=lang, confidence=1.0)
        elif isinstance(envelope.parsed, (CorrectionIntent, ForgetLessonIntent, ShowLessonsIntent, UnsubscribeIntent)):
            envelope = _heuristic_route(user_text)  # only the owner's own words may correct, forget or unsubscribe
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
        if (isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic in ("general", "small_talk")
                and not self._waiting_user_task_id and not self._paused_task_id
                and await asyncio.to_thread(self._needs_an_app, user_text)):  # "put on something calm": he named no app
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)
        if envelope.parsed.intent in _MISREAD_FOR_APPS and await asyncio.to_thread(self._means_an_app, envelope.parsed, user_text):
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)
        if (isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "general" and len(user_text) <= 60
                and re.search(r"[^\W\d_]", user_text) and not self._waiting_user_task_id and not self._paused_task_id):
            wants = await asyncio.to_thread(what_it_wants, self.llm, user_text, self._route_context)
            if wants == "app_help":
                return IntentEnvelope(parsed=AppHelpIntent(text=user_text[:600]), reply_language=lang, confidence=1.0)
            if wants == "chatting" and not re.search(r"[?？]", user_text):  # a question is never brushed off
                envelope = envelope.model_copy(update={"parsed": GeneralHelpIntent(reply_language=lang, topic="small_talk")})
        if isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "small_talk":
            reply = greeting_reply(user_text, lang) or await asyncio.to_thread(mood_reply, self.llm, user_text, lang)
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, topic="small_talk", clarification_prompt=reply),
                                  reply_language=lang, confidence=1.0)
        default_help = GeneralHelpIntent.model_fields["clarification_prompt"].default
        if (
            isinstance(envelope.parsed, GeneralHelpIntent)
            and envelope.parsed.topic == "general"
            and envelope.parsed.clarification_prompt == default_help
            and not detect_send_request(user_text)
        ):
            # Not a request: answer like a chatbot (checked text only, no data, no actions). A reply in the other
            # language is refused by chat_reply, and the fixed greeting in the owner's language is used instead.
            student = await asyncio.to_thread(self._is_student)
            reply = await asyncio.to_thread(
                chat_reply, self.llm, user_text, lang, self._route_context, student) or greeting_reply(user_text, lang)
            if reply:
                envelope = IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=reply),
                    reply_language=lang, confidence=envelope.confidence)
            elif bool(_ZH_RE.search(envelope.parsed.clarification_prompt or "")) != (lang == "zh-HK"):
                envelope = _heuristic_route(user_text)  # the model's help text is in the other language
        return envelope

    def _is_student(self) -> bool:
        conn = connect(self.db_path)
        try:
            return user_kind.is_student(conn)
        finally:
            conn.close()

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
    def _check_message(conn: sqlite3.Connection, intent: CheckMessageIntent, *, llm: Any = None) -> str:
        """'Is this a scam?' / 'Is this email safe?' Pasted text goes to the local AI (scam_check) and is never
        stored; stored messages by #id are checked from their saved content. No link is ever opened."""
        lang = intent.reply_language
        zh = lang == "zh-HK"
        if intent.text:
            from secretary.pipeline import scam_check

            res = scam_check.check_pasted_text(llm, intent.text)
            return scam_check.format_chat_reply(res, lang=lang)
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
