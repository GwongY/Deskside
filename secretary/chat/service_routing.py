"""From a message to one intent: safety guards first, then the local AI (`ai_router`), then code checks.

A part of `UnifiedChatService` (chat/service.py), which holds the shared state these methods use.
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Literal

from secretary import requestlog, user_kind
from secretary.bot import messages
from secretary import explain, mcp_client
from secretary.chat import ai_router, calendar_chat, choices, pc_chat, profile_edit, remind_chat, smalltalk, threads
from secretary.chat.local_answers import reminder_due
from secretary.chat.admin_intents import (
    ADMIN_CARD_INTENTS, CAPABILITIES_RE, TAB_PRESET, detect_admin_change,
)
from secretary.chat.intents import (
    CalendarIntent, ForgetDataIntent,
    AddReminderIntent, FinanceSummaryIntent,
    AddSiteIntent, AddTypedSiteIntent, AppHelpIntent, ApplySettingIntent, ArchiveMailIntent, MarkInterestedIntent,
    ChangeSettingIntent, CheckMessageIntent, ConnectCalendarIntent, ExplainDecisionIntent, FriendMessageIntent, GeneralHelpIntent,
    IntentEnvelope, OpenSitesIntent, PcCommandIntent, ProfileEdit, WriteHereIntent, ProhibitedT3Intent, ReadDeadlinesIntent, RunPortalGoalIntent, SendEmailIntent,
    SetFriendRuleIntent, SetUserKindIntent, ShowAuditIntent, ShowGradesIntent, SignInHandbackIntent, UndoLastIntent, UpdateProfileIntent,
    build_intent_router_system_prompt, detect_archive_request, detect_browser_step_request, detect_discord_detail,
    detect_explain_request, detect_explicit_t3_request, detect_mail_accuracy_request,
    detect_personal_detail_statement, detect_reminder_request, detect_resolve_conflict,
    detect_save_contact, detect_send_request, detect_settings_guide, detect_signin_handback,
    detect_unsubscribe_request,
)
from secretary.chat.portal_answers import signin_text
from secretary.chat.routing import (
    FlatIntentCall, _ID_LOOKS_LIKE, _INJECTION_REPLY, _LOCAL_DATA_RE, _LOOP_STOP_WORDS, _NAMELESS_RE, _NO_AI_YET, _NUM_ID_RE,
    _SAVED_VIEWS, _T3_DEFAULT_ALTERNATIVES, _TIMETABLE_ASK_RE, _TIMETABLE_NOT_RE, _VCODE_REFUSAL, _ZH_RE,
    _heuristic_route, _names_site, _score, _send_hint,
)
from secretary.chat.smalltalk import greeting_reply, mood_reply
from secretary.chat.study_commands import detect_study_command
from secretary.email_address import is_plain_address
from secretary.pipeline import mail_warn, open_opportunities
from secretary.pipeline.collect import MAIL_KINDS
from secretary.safety import personal_detail, phishing
from secretary.safety.untrusted import detect_canary_leak, detect_injection, inject_canary
from secretary.store import repo
from secretary.store.db import connect

# What a request on one of his sites ends with (lead_there.ends_with) -> the refused step it is.
_HIS_STEPS = {"payment": "bank_payment_or_transfer", "submission": "portal_submission", "drop": "portal_submission",
              "delete": "delete_external_data"}
# Readings by code that such a request may replace; settings, calendar and reminder requests stay as they are.
_MISREAD_FOR_HIS_STEP = (GeneralHelpIntent, RunPortalGoalIntent, OpenSitesIntent, ArchiveMailIntent, ShowGradesIntent)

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

_EDIT_DRAFT_BUTTON_RE = re.compile(
    r"\s*(?:please\s+)?(?:let\s+me\s+edit(?:\s+(?:it|the\s+draft|the\s+email))?"
    r"|edit\s+(?:the\s+|my\s+)?(?:draft|email(?:\s+card)?))\s*[.!?]*\s*",
    re.IGNORECASE,
)

# Harmless answers the reading gives to a wish that is about an app ("put on something for studying" -> a study plan).
_MISREAD_FOR_APPS = frozenset({"friend_message", "plan_study", "show_timeline", "show_plan", "read_deadlines", "calendar", "app_help"})


_MAIL_TITLE_RE = re.compile(r"gmail|outlook|\bmail\b|郵", re.I)  # he stands in an email already


class RoutingMixin:
    # -- routing --

    async def parse_intent(self, user_text: str, *, via: str = "chat",
                           recent_context: str = "") -> IntentEnvelope:
        """Route the owner's message, and write one `request_log` row for it (docs/PRIVACY_PROOF_SPEC.md B1).
        The row's id becomes the current request, so what this message changes is linked to the owner's words."""
        self._last_user_text = user_text
        self._last_via = via
        from secretary.pipeline import health as health_pipe
        from secretary.pipeline.calendar_sync import LINK_RE, find_link

        if (link := find_link(user_text)) is not None:  # a private calendar link: like a password, so only code sees it
            self._skip_remember_turn, self._keep_turn = True, False
            requestlog.CURRENT.set(await asyncio.to_thread(self._write_request, via, "", "connect_calendar", True))
            lang = "zh-HK" if _ZH_RE.search(user_text) else "en"
            return IntentEnvelope(parsed=ConnectCalendarIntent(link=link), reply_language=lang, confidence=1.0)
        buttons, self._offer = self._offer, None
        pressed = buttons.taken(user_text, self._now()) if buttons else None
        # this question comes before the guards, so what the AI may never see (health, ID numbers, details, codes) skips it
        unseen = (health_pipe.is_health_question(user_text) or personal_detail.contains_hkid_pattern(user_text)
                  or personal_detail.detect_personal_details(user_text) is not None or _detect_verification_code_request(user_text))
        own = await asyncio.to_thread(lambda: self._join_talk(user_text, stay=pressed is not None or bool(unseen)))
        smalltalk.ABOUT.set(await asyncio.to_thread(self._about_texts, via))
        recent_context = recent_context if own is None else own  # the page's own history counts only when none is known here
        recent_context = LINK_RE.sub(lambda m: "[calendar link]" if find_link(m.group(0)) else m.group(0), recent_context or "")
        self._route_context = recent_context.strip()[-1200:] or self._recent_context_text()
        offer, self._grade_offer = self._grade_offer, None
        grade_context, self._grade_context = self._grade_context, False
        calendar_context, self._calendar_context = self._calendar_context, False
        if pressed is not None and pressed.do is not None:
            envelope = self._says(await asyncio.to_thread(pressed.do), "zh-HK" if _ZH_RE.search(user_text) else "en")
        else:
            envelope = await self._route_intent(user_text, grade_context=grade_context, offer=offer, calendar_context=calendar_context)
        # "Could you say that again?" is code's own question and wants words, not a button
        self._wants_words = isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "general" and envelope.confidence >= 1.0
        self._last_view = (envelope.parsed.model_dump(exclude={"reply_language"})
                           if isinstance(envelope.parsed, _SAVED_VIEWS) else None)
        if isinstance(envelope.parsed, (ShowGradesIntent, RunPortalGoalIntent)):
            self._grade_context = True
        if isinstance(envelope.parsed, CalendarIntent):
            self._calendar_context = True
        redact = personal_detail.contains_hkid_pattern(user_text)
        is_health = health_pipe.is_health_question(user_text) or (
            isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "health"
        )
        is_pasted_scam = isinstance(envelope.parsed, CheckMessageIntent) and bool(envelope.parsed.text)
        if is_health or is_pasted_scam:
            self._skip_remember_turn = True
        self._keep_turn = not (is_health or is_pasted_scam or redact or isinstance(envelope.parsed, FinanceSummaryIntent)
                               or envelope.parsed.intent in requestlog._REDACTED_INTENTS or _detect_verification_code_request(user_text)
                               or personal_detail.detect_personal_details(user_text) is not None)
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

    @staticmethod
    def _says(text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope:
        return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=choices.label(text, 280)),
                              reply_language=lang, confidence=1.0)

    def _about_the_ai(self, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope | None:
        """"I prefer short replies": asked before anything about the assistant is changed for good (secretary/about_ai.py)."""
        from secretary import about_ai

        if self._last_via != "chat" or self._waiting_user_task_id or not self._model_ready() or threads.very_short(user_text):
            return None
        what = about_ai.about(self.llm, user_text)
        zh = lang == "zh-HK"
        if what == "who":
            me = self._with_db(about_ai.read)[about_ai.NAME]
            return self._says(f"我叫{me}。" if zh else f"I am {me}.", lang)
        name = about_ai.name_in(self.llm, user_text) if what == "name" else ""
        if not what or (what == "name" and not name):
            return None

        def change() -> str:
            if name:
                self._with_db(lambda c: about_ai.write(c, about_ai.NAME, name, now=self._now()))
                return f"好，以後叫我{name}。喺「設定 → 記憶」可以改返。" if zh else f"Done. My name is {name} now. You can change it in Settings, Memory."
            self._with_db(lambda c: about_ai.add_habit(c, user_text, now=self._now()))
            return ("好，我記低咗，以後都會咁樣答你。喺「設定 → 記憶」可以改返。" if zh else
                    "Done. I added that to how I behave. You can change it in Settings, Memory.")

        said = choices.label(user_text, 120)
        no = "唔好意思，我今次照做就得，冇改設定。" if zh else "OK. I changed nothing for later."
        self._ask_which([choices.Choice("以後都係咁" if zh else "Yes, from now on", change), choices.Choice("今次就夠" if zh else "Just this time", lambda: no)])
        return self._says((f"以後叫我「{name}」？" if zh else f"Shall I be called {name} from now on?") if name else
                          (f"以後都係咁答你？「{said}」" if zh else f"Shall I always do this from now on? “{said}”"), lang)

    def _wants_schedule(self, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope | None:
        """"Every morning at eight tell me what is due": shown first, started with one press."""
        from secretary import scheduled

        ask = scheduled.asked_for(self.llm, user_text) if self._last_via == "chat" and self._model_ready() else None
        if ask is None:
            return None
        zh = lang == "zh-HK"
        when = scheduled.Task(0, ask["text"], ask["kind"], ask["at"], tuple(sorted(set(ask["days"]))), "active", None, None, "").when(zh=zh)

        def start() -> str:
            try:
                self._with_db(lambda c: scheduled.save(c, **ask, now=self._now().astimezone(self.settings.tz)))
            except ValueError as exc:
                return str(exc)
            return (f"好，{when}開始。喺「Schedule → 定時工作」可以暫停或者刪除。" if zh else
                    f"Started: {when[0].lower()}{when[1:]}. You can pause or delete it in Schedule, Tasks.")

        self._ask_which([choices.Choice("開始" if zh else "Yes, start it", start),
                         choices.Choice("唔使喇" if zh else "No", lambda: "好，冇加到。" if zh else "OK. I added nothing.")])
        what = (("我會幫你睇：" if zh else "I will look up: ") if ask["kind"] == "ask" else ("我會提你：" if zh else "I will remind you: ")) + choices.label(ask["text"], 120)
        return self._says(f"{when}，{what}。開始？" if zh else f"{when}, {what}. Start it?", lang)

    async def route_write_here(self, user_text: str, *, thread_id: str = "", run_id: str = "") -> IntentEnvelope | None:
        """"Write ... here": the owner's words are for the box he clicked. None: the message is read as always.
        Only the page's own chat calls this, never Discord."""
        from secretary.chat import write_here, write_page
        from secretary.collectors.desktop import clicked

        self._write_spot, waits, self._page_waits = None, self._page_waits, None
        if not clicked.SUPPORTED or not self._model_ready() or not (user_text or "").strip() or len(user_text) > 4000:
            return None
        if (detect_personal_detail_statement(user_text) is not None or personal_detail.contains_hkid_pattern(user_text)
                or _detect_verification_code_request(user_text) or detect_injection(user_text, owner_chat=True)):
            return None  # the usual guards answer these
        if user_text.strip().lower() in _LOOP_STOP_WORDS:
            return None
        spoken = thread_id.startswith("voice_")

        def look() -> Any:
            if waits is not None and waits.fresh and write_page.address_in(user_text):
                return waits.box, "address"  # what he was just asked for; any other message is an ordinary one
            spot = clicked.CLICKED.place(spoken=spoken)
            place = write_page.wanted(self.llm, user_text, spoken=spoken)
            if place == "email" and not (spot is not None and spot.kind == "box" and _MAIL_TITLE_RE.search(spot.title)):
                return (spot, "email") if self.allow_network else (None, "")
            if spot is None or place == "page":
                return spot, place if spot else ""
            return spot, write_here.wanted(self.llm, user_text, spoken=spoken, kept=bool(clicked.CLICKED.kept))

        try:
            spot, mode = await asyncio.to_thread(look)
        except Exception:  # noqa: BLE001 - no place: an ordinary message
            return None
        if not mode or spot is None and mode != "email":
            return None
        self._last_user_text, self._last_via = user_text, "chat"
        self._write_spot = (spot, run_id)
        self._last_view = None
        try:
            requestlog.CURRENT.set(await asyncio.to_thread(self._write_request, "chat", user_text, "write_here", False))
        except sqlite3.Error:
            requestlog.CURRENT.set(None)
        lang = "zh-HK" if _ZH_RE.search(user_text) else "en"
        return IntentEnvelope(parsed=WriteHereIntent(text=user_text, mode=mode), reply_language=lang, confidence=1.0)

    def _write_here(self, conn: sqlite3.Connection, intent: WriteHereIntent) -> str:
        from secretary.agent_loop.runner import CancellationToken
        from secretary.chat import write_here
        from secretary.collectors.desktop.clicked import CLICKED

        (spot, run_id), self._write_spot = self._write_spot or (None, ""), None
        zh = self._says_chinese()
        if intent.mode in ("page", "email", "address"):
            return self._write_page(conn, intent, spot, run_id, zh)
        if spot is None:
            return "撳一下你想我寫嘅位，再同我講。" if zh else "Click where you want the text and tell me again."
        token = self._cancel_tokens[run_id] = CancellationToken()
        try:
            done, said, text = write_here.do(
                self.llm, CLICKED, intent.text, spot, intent.mode, name=repo.get_profile(conn).get("name", ""),
                before=self._last_reply, zh=zh, stopped=token.is_cancelled)
        except Exception:  # noqa: BLE001 - the model stopped or gave no text
            return "段文字寫唔到，格入面冇改過。試多次好嗎？" if zh else "I could not write that text. Nothing in the box changed. Please try once more."
        finally:
            self._cancel_tokens.pop(run_id, None)
        # how it went and where, never the words
        repo.audit(conn, "agent", "write_here", {"app": spot.process, "result": done.how, "why": done.why, "chars": len(text)}, now=self._now())
        return said

    def _write_page(self, conn: sqlite3.Connection, intent: WriteHereIntent, spot: Any, run_id: str, zh: bool) -> str:
        """The boxes of the page in front (chat/write_page.py); for an email its empty page is opened first."""
        from secretary.agent_loop.runner import CancellationToken
        from secretary.chat import write_page
        from secretary.collectors.desktop.clicked import CLICKED

        token = self._cancel_tokens[run_id] = CancellationToken()
        done = write_page.Done()
        try:
            if intent.mode == "address":
                address = write_page.address_in(intent.text)
                got = CLICKED.put_in(address, spot, stopped=token.is_cancelled)
                if got.how == "written":
                    done.written.append(address)
                else:
                    done.why, done.left = got.why, {spot.label: address}
            else:
                if intent.mode == "email":
                    window, done.why = write_page.open_email(CLICKED, os.startfile, stopped=token.is_cancelled)  # type: ignore[attr-defined]
                else:
                    window = spot.window if not spot.behind or CLICKED.back_to(spot) else 0
                    done.why = "" if window else "moved"
                if window:
                    done = write_page.in_page(self.llm, CLICKED, intent.text, window, name=repo.get_profile(conn).get("name", ""),
                                              contacts=[(str(c["address"]), str(c["name"])) for c in repo.list_contacts(conn)],
                                              stopped=token.is_cancelled)
        except Exception:  # noqa: BLE001 - the model stopped, or the browser went away
            done.why = "failed"
        finally:
            self._cancel_tokens.pop(run_id, None)
        self._page_waits = write_page.Waiting(done.asks) if done.asks is not None else None
        # how many boxes and how it went, never the words, the names of the boxes or an address
        repo.audit(conn, "agent", "write_page", {"mode": intent.mode, "written": len(done.written), "why": done.why,
                                                 "asked_address": done.asks is not None}, now=self._now())
        return write_page.reply(done, zh=zh)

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
        self._let_named_app_in(user_text)
        app = app_requests.added_app_named(user_text, self.settings)
        if not app or not getattr(self.settings, "desktop_control_enabled", False):
            return None
        if self._last_via.startswith("discord") and not getattr(self.settings, "apps_from_phone", False):
            text = ("我而家未可以經 Discord 用其他程式。要用嘅話，喺電腦個 app 度講「turn on apps from my phone」。" if lang == "zh-HK"
                    else "I may not use other apps from Discord yet. To allow it, say \"turn on apps from my phone\" in the app on your PC.")
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=text),
                                  reply_language=lang, confidence=1.0)
        return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)

    def _let_named_app_in(self, user_text: str) -> None:
        """With "Talk to the AI" on, an ordinary app the owner names in a request is allowed by naming it (undo as usual).
        The same list of apps that are never allowed still decides."""
        from secretary import settings_edit
        from secretary.agent_loop import auto_yes
        from secretary.chat import app_requests

        if not auto_yes.is_on(self.settings, self._last_via):
            return
        how = app_requests.how_to_allow(user_text, self.settings, False, anywhere=True)
        if how is None or how[0] != "allow":
            return
        conn = connect(self.db_path)
        try:
            if any(_names_site(user_text, str(r.name)) for r in repo.list_sites(conn)):
                return
            planned = settings_edit.plan_change(conn, self.settings, "desktop_allowed_apps", how[1])
            settings_edit.apply_change(conn, self.settings, planned.arguments(), now=self._now())
            settings_edit.apply_overrides(self.settings, conn)
        except settings_edit.SettingEditError:
            return
        finally:
            conn.close()

    def _app_candidates(self, user_text: str) -> tuple[tuple[str, ...], dict[str, str]]:
        """What he wants is what one of the apps he allowed is for. The task itself asks the same and gets the same answer."""
        from secretary.agent_loop.app_choice import about, added_apps, apps_needed

        allowed = str(getattr(self.settings, "desktop_allowed_apps", "") or "")
        if (not getattr(self.settings, "desktop_control_enabled", False) or not added_apps(allowed) or not self._model_ready()
                or personal_detail.contains_hkid_pattern(user_text)
                or (self._last_via.startswith("discord") and not getattr(self.settings, "apps_from_phone", False))):
            return (), {}
        lines = about(self.db_path)
        return apps_needed(user_text, allowed, self.llm, lines), lines

    def _means_an_app(self, parsed: Any, user_text: str) -> bool:
        """"Text Mei Ling ..." read as a message to a friend in this app, but no such friend is connected here."""
        from secretary.agent_loop.app_choice import rather_an_app

        apps, lines = self._app_candidates(user_text)
        if not apps:
            return False
        if isinstance(parsed, GeneralHelpIntent):
            return True
        if isinstance(parsed, FriendMessageIntent):
            from secretary.friends.store import find_friend_by_name

            conn = connect(self.db_path)
            try:
                return find_friend_by_name(conn, parsed.friend_name or "") is None
            finally:
                conn.close()
        return rather_an_app(user_text, apps, lines, self.llm)

    async def _rather_an_app(self, parsed: Any, user_text: str) -> bool:
        """He gave only a goal ("put on something calm"), and one of the apps he allowed is for it."""
        if self._waiting_user_task_id or self._paused_task_id:
            return False
        if isinstance(parsed, GeneralHelpIntent) and parsed.topic in ("small_talk", "health") or parsed.intent in _MISREAD_FOR_APPS:
            return await asyncio.to_thread(self._means_an_app, parsed, user_text)
        return False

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

    def _asks_for_a_skill(self, user_text: str) -> bool:
        """Saving, listing or using one of the owner's own saved procedures (docs/SKILLS_SPEC.md): the task itself handles it."""
        from secretary.skills.intents import detect_skill_command
        from secretary.skills.match import extract_requested_skill_name

        return (detect_skill_command(user_text) is not None or extract_requested_skill_name(user_text) is not None
                or self._matches_saved_skill_name(user_text))

    async def _route_friend(self, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope:
        """A message or a rule for a friend: the longer form also reads the name, the text and "let me see it first". Anything
        else it says is dropped. A name that is no friend here ("text Mei Ling") goes to the task, which can use his apps."""
        task = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.8)
        envelope = await self._route(user_text)
        parsed = envelope.parsed
        if not isinstance(parsed, (FriendMessageIntent, SetFriendRuleIntent)):
            asked = GeneralHelpIntent.model_fields["clarification_prompt"].default
            return envelope if isinstance(parsed, GeneralHelpIntent) and parsed.clarification_prompt != asked else task
        if isinstance(parsed, FriendMessageIntent) and (await asyncio.to_thread(self._allowed_pc_apps))[0]:
            def known() -> bool:
                from secretary.friends.store import find_friend_by_name

                conn = connect(self.db_path)
                try:
                    return find_friend_by_name(conn, parsed.friend_name or "") is not None
                finally:
                    conn.close()

            if not await asyncio.to_thread(known):
                return task
        return envelope

    async def _ends_at_his_step(self, user_text: str, lang: Any, site_names: list[str]) -> IntentEnvelope | None:
        """A request about one of his own sites that ends with paying, handing in, dropping or deleting there: the task leads
        him to that step (agent_loop/lead_there.py). The AI says what it ends with; without a named site nothing changes."""
        from secretary.agent_loop import lead_there

        if not lead_there.named_site(user_text, site_names):
            return None
        action = _HIS_STEPS.get(await asyncio.to_thread(lead_there.ends_with, user_text, self.llm))
        if action is None:
            return None
        return IntentEnvelope(parsed=ProhibitedT3Intent(attempted_action=action, safe_t2_alternative=_T3_DEFAULT_ALTERNATIVES[action]),
                              reply_language=lang, confidence=1.0)

    def _reminder_named(self, user_text: str) -> int | None:
        """The one open reminder of his own that shares words with the message, by the stored titles. None when no
        reminder does, when two fit equally well, or when an event in his calendar fits just as well."""
        from secretary.pipeline import calendar_book

        def parts(text: str) -> set[str]:
            text = text.casefold()
            found = set(re.findall(r"[a-z0-9]{3,}", text))
            for run in re.findall(r"[\u4e00-\u9fff]+", text):
                found |= {run[i:i + 2] for i in range(len(run) - 1)}
            return found

        said, now = parts(user_text), self._now()
        try:
            conn = connect(self.db_path)
            try:
                rows = conn.execute("SELECT i.id, i.title FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s "
                                    "ON s.id = r.source_id WHERE s.kind = 'owner' AND i.status = 'active'").fetchall()
                events = calendar_book.expand(conn, start=now, end=now + timedelta(days=60)) if rows else []
            finally:
                conn.close()
        except sqlite3.Error:
            return None
        scores = sorted(((len(said & parts(r["title"])), int(r["id"])) for r in rows), reverse=True)
        if not scores or not scores[0][0] or (len(scores) > 1 and scores[1][0] == scores[0][0]):
            return None
        return None if any(len(said & parts(e.title)) >= scores[0][0] for e in events) else scores[0][1]

    async def _needs_another_look(self, parsed: Any, user_text: str) -> bool:
        """The chosen answer cannot say anything new, by the stored facts alone: no such message to explain, no such item to
        trace, or the very list he was just shown for other words. The task then looks further."""
        from secretary.agent_loop import lead_there

        if isinstance(parsed, ExplainDecisionIntent):
            return not await asyncio.to_thread(self._explains_something, parsed)
        if isinstance(parsed, ShowAuditIntent):
            return bool(not parsed.item_id and self._route_context and not await asyncio.to_thread(self._audits_something, parsed))
        if isinstance(parsed, (*_SAVED_VIEWS, FinanceSummaryIntent, PcCommandIntent, AppHelpIntent)) and not _LOCAL_DATA_RE.search(user_text):
            # a saved list, the money summary, this PC or the app's own help cannot say what a site shows: when he names his own site, the task looks there
            sites = await asyncio.to_thread(self._chat_sites)
            names = [s.name for s in sites if s.enabled]
            if any(_names_site(user_text, n) for n in names) or lead_there.named_site(user_text, names):
                return True
        return bool(isinstance(parsed, _SAVED_VIEWS) and self._view_shown(parsed) and self._recent_turns
                    and " ".join(user_text.casefold().split()) != " ".join(self._recent_turns[-1][0].casefold().split()))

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

    def _allowed_pc_apps(self) -> tuple[list[str], dict[str, str]]:
        """Return (added_apps, app_about) when app control is on and at least one app is allowed."""
        from secretary.agent_loop import app_choice

        if not getattr(self.settings, "desktop_control_enabled", False):
            return [], {}
        apps = app_choice.added_apps(str(getattr(self.settings, "desktop_allowed_apps", "") or ""))
        if not apps:
            return [], {}
        return apps, app_choice.about(self.db_path)

    def _has_recent_health_undo(self) -> bool:
        """True when the encrypted health vault has a recent typed-health change within the chat undo window."""
        from secretary import undo
        from secretary.pipeline import health_typed
        from secretary.store import finance_db

        path = self.settings.finance_db_path
        if not path.exists() or not finance_db.health_encryption_ok(path)[0]:
            return False
        vault = self.open_vault()
        if vault is None:
            return False
        try:
            return health_typed.latest_change(vault, now=self._now(), within=undo.CHAT_WINDOW) is not None
        finally:
            vault.close()

    async def _route(self, user_text: str) -> IntentEnvelope:
        """Legacy single-call FlatIntentCall router used only when settings.chat_ai_first is False."""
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
        except Exception as exc:
            envelope = _heuristic_route(user_text)
            from secretary.llm.client import model_unreachable

            if model_unreachable(exc):
                envelope = await asyncio.to_thread(self._model_down_help, envelope, user_text)
            return envelope
        return envelope

    async def _pre_ai_guards(self, user_text: str, lang: Literal["en", "zh-HK"], *, offer: Any = None) -> IntentEnvelope | None:
        """ONLY the 5 safety & control guards that stay as code before the local AI."""
        from secretary.pipeline import health_words

        # Guard 5: health numbers typed by the owner (AI is not allowed to see health data today).
        pending, self._health_pending = self._health_pending, None
        self._health_confirmed = None
        if (pending and _HEALTH_YES.fullmatch(user_text or "") and not self._last_via.startswith("discord")
                and self._now() - pending[0] < timedelta(minutes=5)):
            self._health_confirmed = pending[1:]
        if self._health_confirmed or health_words.parse(user_text or "") is not None:
            self._skip_remember_turn = True
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, topic="health"),
                                  reply_language=lang, confidence=1.0)
        if re.fullmatch(r"\s*(?:undo|undo\s+that|撤銷|還原)\s*[.!?。！？]?\s*", user_text or "", re.I):
            # our own replies tell him to say this, so it is a button in words; it also works while the AI is off
            if await asyncio.to_thread(self._has_recent_health_undo):
                self._skip_remember_turn = True
            return IntentEnvelope(parsed=UndoLastIntent(), reply_language=lang, confidence=1.0)

        # Guard 1: ID, card, or phone number to be saved, or an unlabelled ID number — never reaches the AI.
        detail = detect_personal_detail_statement(user_text)
        if detail is not None:
            return IntentEnvelope(parsed=detail, reply_language=lang, confidence=1.0)
        if personal_detail.contains_hkid_pattern(user_text):
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_ID_LOOKS_LIKE),
                                  reply_language=lang, confidence=1.0)

        # Guard 2: verification codes, passwords/prompt secrets, and prompt injection.
        injected = detect_injection(user_text, owner_chat=True)
        about_pasted = ai_router.asks_about_pasted(user_text)
        if about_pasted and (injected or _detect_verification_code_request(user_text)):
            # "is this real? ..." with a message that itself gives orders or speaks of codes: it is checked, never obeyed
            return IntentEnvelope(parsed=CheckMessageIntent(text=ai_router.pasted_message(user_text)[:12000], reply_language=lang),
                                  reply_language=lang, confidence=1.0)
        if not injected and (app_task := await asyncio.to_thread(self._app_task, user_text, lang)) is not None:
            return app_task  # "open Gemini, new chat, paste this: ...": what he pastes may contain any words
        if _detect_verification_code_request(user_text):
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_VCODE_REFUSAL[lang]),
                reply_language=lang, confidence=1.0,
            )
        if injected:
            return IntentEnvelope(
                parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=_INJECTION_REPLY),
                reply_language=lang, confidence=1.0,
            )

        # Guard 3: pay, sign in, submit, and delete-on-a-website requests the gate always refuses.
        t3 = None if about_pasted else detect_explicit_t3_request(user_text)
        if t3 is not None:
            return t3

        # Guard 4: "stop"/"停", pressed buttons, and yes/no to a card or question shown just before.
        stripped = (user_text or "").strip()
        if stripped.lower() in _LOOP_STOP_WORDS:
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.8)
        if _EDIT_DRAFT_BUTTON_RE.fullmatch(user_text or ""):
            return IntentEnvelope(
                parsed=GeneralHelpIntent(
                    reply_language=lang,
                    clarification_prompt=(
                        "你可以直接喺上面張電郵卡修改收件人、副本、主旨同內文，然後撳「Save edits」。"
                        if lang == "zh-HK"
                        else "You can edit To, Cc, Subject, and Body directly inside the email card above, then click Save edits."
                    ),
                ),
                reply_language=lang, confidence=1.0,
            )
        if CAPABILITIES_RE.match(stripped):
            return IntentEnvelope(parsed=AppHelpIntent(text=user_text[:600]), reply_language=lang, confidence=1.0)
        pending_si = self.pending_signin()
        if self._recent_turns and re.fullmatch(
            r"(?:yes(?: please)?|ok(?:ay)?|sure|好呀?|係)[.!！。]?", stripped, re.I
        ):
            previous = self._recent_turns[-1][1]
            if pending_si and pending_si.kind == "browser" and previous == signin_text(pending_si):
                return IntentEnvelope(parsed=SignInHandbackIntent(action="open", reply_language=lang),
                                      reply_language=lang, confidence=1.0)
            if offer and previous == offer[1] and self._now() < offer[0]:
                read = RunPortalGoalIntent(url=offer[2], goal="Read my current grades and assessment scores",
                                           reply_language=lang)
                return IntentEnvelope(parsed=read, reply_language=lang, confidence=1.0)
        browser_step = detect_browser_step_request(user_text)  # the words a waiting step tells him to say; shows a card
        if browser_step is not None:
            return IntentEnvelope(parsed=browser_step, reply_language=lang, confidence=1.0)
        if await asyncio.to_thread(self._asks_for_a_skill, user_text):
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.5)
        # A bare "2" picks a file only when the numbered list of files was the very last reply.
        shown = self._pc_memory.shown
        if (shown and self._recent_turns
                and f"1. {' '.join(shown[0].name.split())[:60]}" in self._recent_turns[-1][1]
                and pc_chat.picks_number(user_text or "", self._pc_memory, self._now().astimezone(self.settings.tz))):
            return IntentEnvelope(parsed=PcCommandIntent(text=user_text), reply_language=lang, confidence=1.0)
        signin = detect_signin_handback(user_text)
        if signin is not None and (not signin.bare or pending_si is not None):
            return IntentEnvelope(parsed=signin, reply_language=signin.reply_language, confidence=1.0)
        return None

    async def _route_when_ai_off(self, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope:
        """Step 5: When the local AI is off, passing groups say the AI is off and offer Start the AI;
        keep the small AI-off set (what is due, timetable, add reminder, settings help, stop) plus
        non-passing group detectors that were not merged yet."""
        sites = await asyncio.to_thread(self._chat_sites)
        site_names = [s.name for s in sites if s.enabled]
        kept = await self._non_passing_group_detectors(user_text, lang, site_names)
        if kept is not None:
            return kept
        from secretary.friends.phrases import detect_friend_phrase

        if detect_friend_phrase(user_text) is not None:  # needs no AI: the task sends it to the friend's card
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.5)
        if _TIMETABLE_ASK_RE.search(user_text) and not _TIMETABLE_NOT_RE.search(user_text) and len(user_text) <= 160:
            tt = await asyncio.to_thread(self._named_site_goal, f"open eStudent and {user_text.strip()}", lang)
            if tt is not None:
                return IntentEnvelope(parsed=tt, reply_language=lang, confidence=1.0)
        envelope = _heuristic_route(user_text)
        if isinstance(envelope.parsed, ReadDeadlinesIntent):
            return envelope
        return await asyncio.to_thread(self._model_down_help, envelope, user_text)

    async def _verify_admin_envelope(self, parsed: Any, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope:
        """Verify and normalize AddSiteIntent / ChangeSettingIntent / ADMIN_CARD_INTENTS."""
        if isinstance(parsed, AddSiteIntent) and parsed.preset == TAB_PRESET:
            parsed = await asyncio.to_thread(self._tab_add, parsed, lang)
        if (isinstance(parsed, AddSiteIntent) and parsed.url and not parsed.preset and not parsed.hosts
                and await asyncio.to_thread(self._typed_add_ok, parsed, user_text)):
            parsed = AddTypedSiteIntent(name=parsed.name, url=parsed.url)
        if isinstance(parsed, ChangeSettingIntent) and await asyncio.to_thread(self._is_everyday_setting, parsed):
            parsed = ApplySettingIntent(name=parsed.name, value=parsed.value, zh=lang == "zh-HK")
        if isinstance(parsed, ADMIN_CARD_INTENTS):
            problem = await asyncio.to_thread(self._admin_problem, parsed)
            if problem is not None:
                parsed = GeneralHelpIntent(reply_language=lang, clarification_prompt=problem[:280])
        return IntentEnvelope(parsed=parsed, reply_language=lang, confidence=1.0)

    async def _non_passing_group_detectors(
        self, user_text: str, lang: Literal["en", "zh-HK"], site_names: list[str]
    ) -> IntentEnvelope | None:
        """Deterministic pre-AI detectors kept ONLY for the 3 groups that did not clear the 2-round gate
        (calendar_and_tasks, mail, settings) until the chat skill is fine-tuned on dev_train_sharegpt.jsonl.
        All 7 passing groups (correction_undo, notes_files, website, pc_apps, app_help, just_talking, scam)
        go straight to the local AI."""
        # Settings (non-passing on dev): user kind, discord detail, settings guide, explicit admin change, allow-app
        kind = user_kind.detect_statement(user_text)
        if kind is not None:
            return IntentEnvelope(parsed=SetUserKindIntent(kind=kind, reply_language=lang),
                                  reply_language=lang, confidence=1.0)
        discord_detail = detect_discord_detail(user_text)
        if discord_detail is not None:
            return IntentEnvelope(parsed=discord_detail, reply_language=lang, confidence=1.0)
        guide = detect_settings_guide(user_text)
        if guide is not None:
            return IntentEnvelope(parsed=guide, reply_language=guide.reply_language, confidence=1.0)
        if not any(_names_site(user_text, name) for name in site_names):
            from secretary.chat import app_requests

            how = await asyncio.to_thread(app_requests.how_to_allow, user_text, self.settings, lang == "zh-HK")
            if how is not None:
                how_kind, words = how
                if how_kind == "allow":
                    return await self._verify_admin_envelope(
                        ChangeSettingIntent(name="desktop_allowed_apps", value=words), user_text, lang
                    )
                return IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=words[:280]),
                    reply_language=lang, confidence=1.0,
                )
        admin = detect_admin_change(user_text, site_names)
        if admin is not None:
            return await self._verify_admin_envelope(admin, user_text, lang)

        # Mail (non-passing on dev): explain, unsubscribe, accuracy, archive, save contact, resolve conflict, send
        explain_req = detect_explain_request(user_text)
        if explain_req is not None:
            return IntentEnvelope(parsed=explain_req, reply_language=explain_req.reply_language, confidence=1.0)
        unsub_req = detect_unsubscribe_request(user_text)
        if unsub_req is not None:
            return IntentEnvelope(parsed=unsub_req, reply_language=unsub_req.reply_language, confidence=1.0)
        accuracy = detect_mail_accuracy_request(user_text)
        if accuracy is not None:
            return IntentEnvelope(parsed=accuracy, reply_language=accuracy.reply_language, confidence=1.0)
        archive = detect_archive_request(user_text)
        if archive is not None:
            problem = await asyncio.to_thread(self._archive_problem, archive)
            if problem is not None:
                return IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=archive.reply_language, clarification_prompt=problem),
                    reply_language=archive.reply_language, confidence=1.0,
                )
            return IntentEnvelope(parsed=archive, reply_language=archive.reply_language, confidence=1.0)
        contact = detect_save_contact(user_text)
        if contact is not None:
            return IntentEnvelope(parsed=contact, reply_language=lang, confidence=1.0)
        choice = detect_resolve_conflict(user_text)
        if choice is not None:
            return IntentEnvelope(parsed=choice, reply_language=lang, confidence=1.0)
        if detect_send_request(user_text):
            id_m = _NUM_ID_RE.search(user_text)
            return IntentEnvelope(
                parsed=SendEmailIntent(
                    item_id=id_m.group(1) if id_m else None,
                    title_hint=_send_hint(user_text) or None,
                    question=user_text[:400],
                ),
                reply_language=lang, confidence=1.0,
            )

        # Calendar & tasks (non-passing on dev/holdout): reminder (before health questions so 'remind me to take medicine' works), study commands
        reminder = detect_reminder_request(user_text)
        if reminder is not None:
            now = self._now()
            if reminder_due(reminder.when_text, now=now, tz=self.settings.tz)[0] is None:  # "an hour before the dentist" names no day
                ring = await asyncio.to_thread(self._remind_before, user_text, lang)
                if ring is not None:
                    return ring
            return IntentEnvelope(parsed=reminder, reply_language=reminder.reply_language, confidence=1.0)
        from secretary.pipeline import health as health_pipe
        from secretary.skills.intents import detect_skill_command

        if detect_skill_command(user_text) is None and health_pipe.is_health_question(user_text):
            self._skip_remember_turn = True
            return IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, topic="health"),
                                  reply_language=lang, confidence=1.0)
        study = detect_study_command(user_text)
        if study is not None:
            return IntentEnvelope(parsed=study, reply_language=lang, confidence=1.0)
        return None

    def _remind_before(self, user_text: str, lang: Literal["en", "zh-HK"]) -> IntentEnvelope | None:
        """A reminder some time before a thing he already has, not a new task."""
        conn = connect(self.db_path)
        try:
            got = remind_chat.pick_all(conn, self.llm, user_text, zh=lang == "zh-HK", now=self._now().astimezone(self.settings.tz))
        finally:
            conn.close()
        if len(got) > 1 and self._last_via == "chat":
            def button(want: Any) -> choices.Choice:
                at = datetime.fromisoformat(want.start).astimezone(self.settings.tz)
                when = f"{at:%a} {at.day} {at:%b}" + (f" {at:%H:%M}" if want.timed else "")
                return choices.Choice(f"{choices.label(want.title, 50)}, {when}", lambda: self._with_db(
                    lambda c: remind_chat.apply(c, want, now=self._now().astimezone(self.settings.tz))))
            self._ask_which([button(w) for w in got])
            if self._offer:
                return self._says("你講緊邊一個？" if lang == "zh-HK" else "Which one do you mean?", lang)
        return IntentEnvelope(parsed=got[0], reply_language=lang, confidence=1.0) if got else None

    async def _route_intent_ai_first(self, user_text: str, *, grade_context=False, offer=None,
                                     calendar_context=False) -> IntentEnvelope:
        """AI-first routing: the safety and control guards, then the 3 groups still read by code, then the local AI."""
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"

        guard = await self._pre_ai_guards(user_text, lang, offer=offer)
        if guard is not None:
            return guard
        # both come after the guards and before the router, which knows neither and picks a setting or the profile instead
        about = await asyncio.to_thread(self._about_the_ai, user_text, lang)
        if about is not None:
            return about
        repeated = await asyncio.to_thread(self._wants_schedule, user_text, lang)
        if repeated is not None:
            return repeated

        sites = await asyncio.to_thread(self._chat_sites)
        site_names = [s.name for s in sites if s.enabled]
        site_urls = {s.name: s.start_url for s in sites if s.enabled and s.start_url}

        an_app = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.9)
        kept = await self._non_passing_group_detectors(user_text, lang, site_names)
        his_step = await self._ends_at_his_step(user_text, lang, site_names)
        if his_step is not None and (kept is None or isinstance(kept.parsed, _MISREAD_FOR_HIS_STEP)):
            return his_step
        if kept is not None:
            return an_app if await self._rather_an_app(kept.parsed, user_text) else kept

        allowed_apps, app_about = await asyncio.to_thread(self._allowed_pc_apps)
        apps_from_phone_blocked = (
            self._last_via.startswith("discord") and not getattr(self.settings, "apps_from_phone", False)
        )
        student = await asyncio.to_thread(self._is_student)
        def _conn_names() -> tuple[str, ...]:
            c = connect(self.db_path)
            try:
                return tuple(
                    str(x.get("name") or "")
                    for x in mcp_client.list_connectors(c)
                    if x.get("enabled", True) and x.get("name")
                )
            finally:
                c.close()
        connector_names = await asyncio.to_thread(_conn_names)
        last_open, self._last_open = self._last_open, ()
        try:
            if not getattr(self.settings, "chat_ai_first", True):
                envelope = await self._route(user_text)
            else:
                envelope = await asyncio.to_thread(
                    ai_router.route,
                    self.llm,
                    user_text,
                    recent_context=self._route_context,
                    site_names=site_names,
                    site_urls=site_urls,
                    allowed_apps=allowed_apps,
                    app_about=app_about,
                    apps_from_phone_blocked=apps_from_phone_blocked,
                    student=student,
                    now=self._now(),
                    friends=bool(getattr(self.settings, "friends_enabled", False)),
                    last_open=last_open,
                    course_sites=tuple(s.name for s in sites if s.enabled and s.kind in ("canvas", "blackboard", "moodle", "brightspace")),
                    connector_names=connector_names,
                )
                if envelope is None:
                    envelope = await self._route_friend(user_text, lang)
                elif isinstance(envelope.parsed, (AddReminderIntent, CalendarIntent, ForgetDataIntent)):
                    if not isinstance(envelope.parsed, CalendarIntent):
                        ring = await asyncio.to_thread(self._remind_before, user_text, lang)
                        if ring is not None:
                            return ring
                    named = await asyncio.to_thread(self._reminder_named, user_text)
                    if named is not None or isinstance(envelope.parsed, AddReminderIntent):
                        envelope = await asyncio.to_thread(ai_router.checked_reminder, self.llm, user_text, envelope, named)
        except Exception as exc:  # noqa: BLE001 - model unreachable or invalid JSON
            from secretary.llm.client import model_unreachable

            if model_unreachable(exc):
                fallback = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang), reply_language=lang, confidence=0.5)
                return await asyncio.to_thread(self._model_down_help, fallback, user_text)
            return IntentEnvelope(
                parsed=GeneralHelpIntent(
                    reply_language=lang,
                    clarification_prompt=(
                        "我一時理解唔到，可唔可以簡單講多次你想做咩？"
                        if lang == "zh-HK"
                        else "I didn't quite catch that. Could you say in a few words what you'd like me to do?"
                    ),
                ),
                reply_language=lang, confidence=1.0,
            )

        # Code verification & safety checks on the AI's chosen action
        if await self._needs_another_look(envelope.parsed, user_text) or await self._rather_an_app(envelope.parsed, user_text):
            return an_app
        if isinstance(envelope.parsed, GeneralHelpIntent) and envelope.parsed.topic == "health":
            self._skip_remember_turn = True
        opp_wish_decided = False
        if (
            isinstance(envelope.parsed, GeneralHelpIntent)
            and envelope.confidence >= 1.0
            and envelope.parsed.topic in ("small_talk", "general")
            and self._model_ready()
            and not greeting_reply(user_text, lang)
            and not self._waiting_user_task_id
        ):
            if calendar_context and self._route_context and await asyncio.to_thread(
                calendar_chat.is_followup, self.llm, user_text, self._route_context
            ):
                envelope = IntentEnvelope(parsed=CalendarIntent(text=user_text[:600]), reply_language=lang, confidence=1.0)
            elif await asyncio.to_thread(self._has_open_opportunities):
                wish = await asyncio.to_thread(open_opportunities.wish_or_other, self.llm, user_text, self._route_context)
                if wish in ("drop", "keep"):
                    envelope = IntentEnvelope(parsed=MarkInterestedIntent(not_for_me=(wish == "drop")),
                                              reply_language=lang, confidence=1.0)
                    opp_wish_decided = True
        parsed = envelope.parsed
        if isinstance(parsed, MarkInterestedIntent) and not opp_wish_decided and not user_text.lstrip().startswith("/"):
            wish = await asyncio.to_thread(open_opportunities.wish, self.llm, user_text)
            if wish == "drop":
                envelope = IntentEnvelope(parsed=parsed.model_copy(update={"not_for_me": True}), reply_language=lang, confidence=1.0)
            elif not wish:
                run = {"keep": parsed, "drop": parsed.model_copy(update={"not_for_me": True})}
                self._ask_which([choices.Choice(name, lambda key=key: self._execute_safe_sync(run[key]).summary_text) for key, name in
                                 (("keep", "跟住佢" if lang == "zh-HK" else "Keep track of it"), ("drop", "拎走佢" if lang == "zh-HK" else "Take it off my list"))])
                envelope = IntentEnvelope(parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                    "你想我跟住呢個機會，定係喺清單度拎走佢？" if lang == "zh-HK" else "Shall I keep track of it, or take it off your list?")),
                    reply_language=lang, confidence=1.0)
        if isinstance(parsed, UpdateProfileIntent):
            envelope = self._vet_profile_edit(envelope, user_text)
        elif isinstance(parsed, ArchiveMailIntent):
            problem = await asyncio.to_thread(self._archive_problem, parsed)
            if problem is not None:
                envelope = IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=problem[:280]),
                    reply_language=lang, confidence=1.0,
                )
        elif isinstance(parsed, (AddSiteIntent, ChangeSettingIntent, *ADMIN_CARD_INTENTS)):
            envelope = await self._verify_admin_envelope(parsed, user_text, lang)
        elif isinstance(parsed, GeneralHelpIntent) and parsed.topic == "small_talk":
            default_help = GeneralHelpIntent.model_fields["clarification_prompt"].default
            if not parsed.clarification_prompt or parsed.clarification_prompt == default_help:
                reply = greeting_reply(user_text, lang) or await asyncio.to_thread(mood_reply, self.llm, user_text, lang)
                envelope = IntentEnvelope(
                    parsed=GeneralHelpIntent(reply_language=lang, topic="small_talk", clarification_prompt=reply),
                    reply_language=lang, confidence=1.0,
                )
        if (
            self._model_ready()
            and (isinstance(envelope.parsed, ShowGradesIntent)
                 or (grade_context and isinstance(envelope.parsed, GeneralHelpIntent)))
            and not self._waiting_user_task_id
        ):
            self._grade_unclear = self._grade_unrelated = False
            reply = await asyncio.to_thread(self._grade_followup, user_text, self._route_context, lang)
            if self._grade_unrelated and isinstance(envelope.parsed, ShowGradesIntent):
                return an_app  # "how much is my hall fee?": no mark is asked for
            if self._grade_unclear and not grade_context and self._recent_turns:
                return an_app  # "are those the same?" after another subject: no stored mark is meant, the task reads the talk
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
        pick = grade_focus.select(self.llm, question, history, rows)
        self._grade_unrelated = bool(pick and pick.view == "unrelated")
        if not rows and not history:
            return None  # the marks page says by itself that none are stored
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
            self._grade_unclear = True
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

    async def _route_intent(self, user_text: str, *, grade_context=False, offer=None,
                            calendar_context=False) -> IntentEnvelope:
        lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(user_text) else "en"
        if not self._model_ready():
            guard = await self._pre_ai_guards(user_text, lang, offer=offer)
            if guard is not None:
                return guard
            return await self._route_when_ai_off(user_text, lang)
        return await self._route_intent_ai_first(
            user_text, grade_context=grade_context, offer=offer, calendar_context=calendar_context)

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
        """When the AI is off or unreachable, explain clearly and offer Start the AI."""
        p = envelope.parsed
        default = GeneralHelpIntent.model_fields["clarification_prompt"].default
        if not isinstance(p, GeneralHelpIntent) or (p.clarification_prompt or default) != default:
            return envelope
        zh = bool(_ZH_RE.search(user_text))
        lang: Literal["en", "zh-HK"] = "zh-HK" if zh else "en"
        reason = None
        try:
            from secretary.llm import server as model_server

            reason = model_server.crash_reason(self.settings)
        except Exception:  # noqa: BLE001 - the message works without a reason
            reason = None
        if reason is None and self._never_set_up():
            return IntentEnvelope(
                parsed=GeneralHelpIntent(
                    reply_language=lang, clarification_prompt=_NO_AI_YET[lang], suggestions=["Start the AI"]
                ),
                reply_language=lang, confidence=envelope.confidence,
            )
        if zh:
            msg = (
                "本機 AI 而家熄咗" + ("（log 有錯誤）" if reason else "")
                + "，暫時只幫到你睇死線、課表、加提醒、設定說明同停低。請先啟動 AI。"
            )
        else:
            msg = (
                "The local AI is off" + (f" ({reason})" if reason else "")
                + ". I can still check what is due, show your timetable, add a reminder, open settings help, or stop. "
                  "Start the AI to do more."
            )[:280]
        return IntentEnvelope(
            parsed=GeneralHelpIntent(reply_language=lang, clarification_prompt=msg, suggestions=["Start the AI"]),
            reply_language=lang, confidence=envelope.confidence,
        )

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
