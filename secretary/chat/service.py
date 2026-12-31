"""Natural-language router and service executor bridging AG-UI to secretary's local stores.

- The LLM gets a flat, $defs-free `FlatIntentCall` schema (grammar-safe on llama.cpp);
  the result is validated into the strict `IntentEnvelope` in Python.
- With no model (zero-GPU judge sandbox, offline tests) a deterministic bilingual keyword router runs.
- T2 targets are resolved to one exact stored id BEFORE the approval token is signed, and the
  approved action runs on that signed id only (never re-resolved from a fuzzy hint).

The class is in parts: `service_loop`, `service_routing`, `service_portal`, `service_targets` and `service_records`
are mixins of `UnifiedChatService`. Sending email stays in this file: it alone may import the sender.
"""
from __future__ import annotations

import asyncio
import base64
import re
import sqlite3
from dataclasses import replace as dc_replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from secretary import (
    corrections, lessons, logs_view, settings_edit, site_admin, timeline, undo, user_kind, watch as watch_mod,
)
from secretary.bot import commands, messages
from secretary.chat import app_guide, calendar_chat, choices, pc_chat, remind_chat, settings_chat, threads
from secretary.chat.admin_intents import capabilities_text
from secretary.chat.agui_stream import IntentExecutionResult, SendPreparation
from secretary.chat.intents import (
    AppHelpIntent, ApplySettingIntent, CalendarIntent, ConnectCalendarIntent, PcCommandIntent, RemindBeforeIntent,
    SettingWordsIntent, WriteHereIntent,
    AddReminderIntent, AddTypedSiteIntent, AgentStatusIntent, AskNotesIntent, CheckMessageIntent,
    ComplianceReportIntent, CorrectionIntent, ExplainDecisionIntent, FinanceSummaryIntent, ForgetLessonIntent, FriendMessageIntent,
    GeneralHelpIntent, GetCourseFileIntent, IntentUnion, LectureCommandIntent, ListOpportunitiesIntent, ListSitesIntent, MailAccuracyIntent,
    MarkDoneIntent, MarkInterestedIntent, OpenSitesIntent, PauseAgentIntent, PlanStudyIntent,
    ReadDeadlinesIntent, ReplayRecipeIntent, ResolveConflictIntent, RunPortalGoalIntent, SaveContactIntent,
    SavePersonalDetailIntent, SearchMemoryIntent, SendEmailIntent, SetDiscordDetailIntent, SetEffortIntent, SetFriendRuleIntent, SetUserKindIntent,
    SettingsGuideIntent, ShowAuditIntent, ShowBrowserStepIntent, ShowDigestIntent, ShowGradesIntent,
    ShowLessonsIntent, ShowLogsIntent, ShowOpportunityIntent, ShowProfileIntent, ShowRecipeIntent,
    ShowSettingsIntent, ShowSkippedIntent, ShowTimelineIntent, SignInHandbackIntent, SnoozeItemIntent,
    StudyBlockStatusIntent, TeachSiteIntent, ToggleSiteIntent, UndoLastIntent, UnsubscribeIntent,
    UpdatePreferencesIntent, UpdateProfileIntent, UpdateStudyPrefsIntent, UseConnectorIntent, WatchListIntent,
)
from secretary.chat.local_answers import _grades_text, mail_accuracy_text
from secretary.chat.portal_answers import PendingBrowserStep, PendingSignIn, signin_card, signin_text
from secretary.chat.routing import (
    _CC_TAIL, _DRAFT_PLACEHOLDER, _INJECTION_REPLY, _NUM_ID_RE, _QUESTION_SPLIT, _one_line, _owner_question,
    resolve_item_id, resolve_opp_id,
)
from secretary.chat.service_loop import AgentLoopMixin
from secretary.chat.service_portal import PortalMixin
from secretary.chat.service_records import RecordsMixin
from secretary.chat.service_routing import RoutingMixin
from secretary.chat.service_targets import T2TargetsMixin
from secretary.collectors.cdp import CDPConnectionError, connect_cdp
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.email_address import EMAIL_RE, is_plain_address
from secretary.llm.client import JsonLLM
from secretary.pipeline import health_typed, health_words, open_opportunities, study_flow
from secretary.pipeline.send_mail import (
    AutoOutlookClient, EmailValidationError, MAX_RECIPIENTS, MailClient, OutgoingEmail, deliver,
)
from secretary.prefs import describe_study_prefs, load_interests, update_study_prefs
from secretary.safety import outbound, outbound_preview, personal_detail, phishing
from secretary.safety.allowlist import normalize_url
from secretary.safety.approval_token import ApprovalBroker
from secretary.safety.untrusted import detect_injection
from secretary.store import repo
from secretary.store.db import connect

# used from here by other modules and the tests
from secretary import explain  # noqa: F401
from secretary.chat.admin_intents import MODEL_CHANGE_REFUSAL  # noqa: F401
from secretary.chat.browser_steps import _LazyBrowserStepController  # noqa: F401
from secretary.chat.intents import ExportCalendarIntent, IntentEnvelope, detect_send_request  # noqa: F401
from secretary.chat.local_answers import reminder_due  # noqa: F401
from secretary.chat.portal_answers import (  # noqa: F401
    AGENT_QUESTION_TTL_S, SIGNIN_TTL_S, _AUTH_BLOCK_RE, _finish_read, _match_form_control, _page_end_lines,
    _page_end_summary, _portal_findings, _portal_model_note, _portal_reply, _table_preview, browser_step_offer,
)
from secretary.chat.routing import (  # noqa: F401
    FlatIntentCall, _COURSE_RE, _answers_pending_question, _heuristic_route, _hint_tokens,
)
from secretary.collectors.cdp import CDPConnectionError  # noqa: F401


class UnifiedChatService(AgentLoopMixin, RoutingMixin, PortalMixin, T2TargetsMixin, RecordsMixin):
    """Bridges AG-UI natural-language requests to secretary's SQLite stores and commands."""

    def __init__(self, db_path: Path | str, settings: Settings, *, llm: JsonLLM | None = None,
                 allow_network: bool = True, mail_client: MailClient | None = None,
                 approval_broker: ApprovalBroker | None = None,
                 browser_runner: Any = None, url_resolver: Any = None) -> None:
        self.db_path = Path(db_path)
        self.settings = settings
        self.llm = llm
        # False in the public judge sandbox: a visitor must not make the server fetch arbitrary
        # links or send email
        self.allow_network = allow_network
        self._mail_client = mail_client  # tests pass a fake; None -> classic Outlook over COM
        self._approval_broker = approval_broker
        self._unsubscribe_runner = browser_runner  # tests inject a fake isolated-browser runner
        self._unsubscribe_resolver = url_resolver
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
        self._recent_turns: list[tuple[str, str]] = []  # of the talk the newest message belongs to
        self._talks: list[threads.Talk] | None = None  # newest first; None = not read from the database yet
        self._talk: threads.Talk | None = None  # the one the message being answered goes on from
        self._talk_text: str | None = None  # its words for a task; None = the caller's own context counts
        self._offer: choices.Offer | None = None  # the buttons under the last reply
        self._wants_words = False
        self.keeps_chat = True  # False in the public sandbox, which strangers share
        self._keep_turn = True  # False: this message or its answer is private and is not kept
        self._last_user_text = ""
        self._pc_memory = pc_chat.Memory()  # the numbered files of the last answer about this PC
        self._calendar_draft: tuple[datetime, dict[str, Any]] | None = None  # the new event on the last card
        self._last_via = "chat"
        self._page_waits: Any = None  # the empty address box of a page, while the owner is asked for the address
        self._write_spot: Any = None  # the box "write here" is about, and the run it belongs to
        self._last_reply = ""  # what "put that here" may mean
        self._health_pending: tuple[datetime, date, str] | None = None  # a typed number waiting for "yes, delete"
        self._health_confirmed: tuple[date, str] | None = None
        self._health_reply: str | None = None  # the last reply naming a typed number: never kept as chat context
        self._route_context = ""
        self._grade_context = False
        self._calendar_context = False
        self._last_opp_id: int | None = None
        self._grade_unrelated = False  # the last question read as one about marks was about something else
        self._grade_unclear = False  # the last marks question named no stored mark
        self._last_open: tuple[str, ...] = ()
        self._last_view: dict[str, Any] | None = None  # the saved list the previous message was answered with
        self._grade_offer: tuple[datetime, str, str] | None = None

    def _model_ready(self) -> bool:
        if self.llm is None:
            return False
        return not (callable(getattr(self.llm, "offline", None)) and self.llm.offline())

    def _remember_turn(self, user_text: str, reply_text: str) -> None:
        if getattr(self, "_skip_remember_turn", False):
            self._skip_remember_turn = False
            return
        from secretary.pipeline import health as health_pipe

        if health_pipe.is_health_question(user_text or "") or reply_text == self._health_reply:
            return  # "yes" and "undo" have no health words, their answers do
        u = " ".join((user_text or "").split())[:400]
        a = " ".join((reply_text or "").split())[:400]
        if not u or not a:
            return
        if self._recent_turns and self._recent_turns[-1] == (u, a):
            return
        if self._recent_turns and self._recent_turns[-1][0] == u and a.startswith(self._recent_turns[-1][1]):
            self._recent_turns.pop()  # the same reply, now with the words of its card
        self._recent_turns.append((u, a))
        if len(self._recent_turns) > 3:
            self._recent_turns = self._recent_turns[-3:]

    def note_chat_turn(self, user_text: str, reply_text: str) -> None:
        """Keep the latest owner message and reply so the next turn can follow the conversation."""
        private = reply_text == self._health_reply or not self._keep_turn
        self._last_reply = "" if reply_text == self._health_reply else (reply_text or "")[:4000]
        self._remember_turn(user_text, reply_text)
        self._keep_talk(user_text, reply_text, private=private)

    # -- threads (chat/threads.py): every question starts its own, unless it goes on from an earlier one --

    def _known_talks(self) -> list[threads.Talk]:
        if not self.keeps_chat:
            return []
        if self._talks is None:
            try:
                conn = connect(self.db_path)
                try:
                    self._talks = threads.recent(conn, now=self._now())
                finally:
                    conn.close()
            except sqlite3.Error:
                return []
        return [t for t in self._talks if t.turns and (t.at is None or self._now() - t.at <= threads.SHARED_FOR)]

    # -- buttons under a question (chat/choices.py) --

    def _ask_which(self, options: list[choices.Choice]) -> None:
        """Buttons for a question code asks. They count for the very next message only."""
        options = options[:choices.MOST]
        fit = bool(options) and self._last_via == "chat" and self.keeps_chat and choices.apart([c.label for c in options])
        self._offer = choices.Offer(options, self._now() + choices.OPEN_FOR) if fit else None

    async def next_choices(self, reply_text: str) -> list[str]:
        """The buttons for the reply that was just given; [] when it needs the owner's own words."""
        if self._offer is None and self.keeps_chat and not self._wants_words and self._model_ready() and choices.asks(reply_text):
            zh = any("一" <= c <= "鿿" for c in reply_text)
            self._ask_which(await asyncio.to_thread(choices.for_question, self.llm, reply_text, zh=zh))
        return [c.label for c in self._offer.choices] if self._offer else []

    def _with_db(self, do: Any) -> Any:
        conn = connect(self.db_path)
        try:
            return do(conn)
        finally:
            conn.close()

    def _about_texts(self, via: str) -> tuple[str, str]:
        """How the assistant is, and what the owner said about himself (that part stays on this PC)."""
        from secretary import about_ai, memory_learn

        try:
            return self._with_db(lambda c: (about_ai.for_chat(c), memory_learn.for_chat(c) if via == "chat" else ""))
        except sqlite3.Error:
            return "", ""

    def _about_owner_note(self, request: str, via: str) -> str:
        """For a task: how he likes his answers, and the remembered facts that share words with the request."""
        from secretary import about_ai, memory_learn

        try:
            return self._with_db(lambda c: "\n\n".join(x for x in (about_ai.for_task(c), memory_learn.note(c, request) if via == "chat" else "") if x))
        except sqlite3.Error:
            return ""

    def _join_talk(self, user_text: str, *, stay: bool = False) -> str | None:
        """The talk this message belongs to: its words, "" for a new one, None when no talk is known here."""
        self._keep_turn, self._talk, self._talk_text = True, None, None
        known = self._known_talks()
        if not known:
            return None
        at = 0 if stay else threads.pick(self.llm if self._model_ready() else None, user_text, known)
        if at != 0:  # what only the newest talk was about does not belong to this message
            self._recent_turns, self._last_view, self._last_open, self._calendar_draft = [], None, (), None
            self._grade_context, self._grade_offer = False, None
            self._calendar_context, self._last_opp_id = False, None
            if self._waiting_user_task_id:
                self._drop_waiting_question()  # it asked something, and he asks something else now
        if at is None:
            self._talk_text = ""
            return ""
        self._talk = known[at]
        if at:
            self._recent_turns = [(" ".join(u.split())[:400], " ".join(a.split())[:400]) for u, a in self._talk.turns[-3:]]
        self._talk_text = self._talk.text()
        return self._talk.text(turns=2, each=350, most=1200)

    def _keep_talk(self, user_text: str, reply_text: str, *, private: bool) -> None:
        talk, self._talk, self._talk_text = self._talk, None, None
        if private or not self.keeps_chat or not (user_text or "").strip() or not (reply_text or "").strip():
            return
        from secretary.pipeline import health as health_pipe

        if health_pipe.is_health_question(user_text) or personal_detail.contains_hkid_pattern(user_text + "\n" + reply_text):
            return
        talk = talk or threads.Talk(threads.new_key())
        talk.turns, talk.at = [*talk.turns, (user_text, reply_text)][-threads.MAX_TURNS:], self._now()
        self._talks = [talk, *(t for t in self._talks or [] if t.key != talk.key)][:threads.MAX_TALKS]
        try:
            conn = connect(self.db_path)
            try:
                threads.save(conn, talk.key, user_text, reply_text, now=self._now(), via=self._last_via)
            finally:
                conn.close()
        except sqlite3.Error:
            pass  # the answer is there; only the copy for later is missing

    def _opportunity_choices(self, conn: sqlite3.Connection, intent: Any, now: datetime) -> list[choices.Choice]:
        """The open ones his words fit; when they fit none, the newest."""
        from secretary.chat.routing import _hint_tokens

        shown = open_opportunities.open_list(conn, now=now.astimezone(self.settings.tz))
        words = _hint_tokens(intent.title_hint or "", None)
        fit = [x for x in shown if any(w in f"{x.opp.name} {x.opp.organiser or ''}".lower() for w in words)]

        def button(opp: Any) -> choices.Choice:
            return choices.Choice(choices.label(opp.name), lambda: self._execute_safe_sync(
                intent.model_copy(update={"opp_id": str(opp.id), "title_hint": None})).summary_text)
        return [button(x.opp) for x in (fit or shown)[:choices.MOST]]

    def _has_open_opportunities(self) -> bool:
        try:
            conn = connect(self.db_path)
            try:
                return bool(open_opportunities.open_list(conn, now=self._now().astimezone(self.settings.tz)))
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    def _recent_opp_id(self, conn: sqlite3.Connection, now: datetime) -> int | None:
        shown = open_opportunities.open_list(conn, now=now.astimezone(self.settings.tz))
        if self._last_opp_id is not None and any(x.opp.id == self._last_opp_id for x in shown):
            return self._last_opp_id
        if self._route_context:
            ctx_low = self._route_context.casefold()
            hits = [
                x.opp.id for x in shown
                if x.opp.id is not None and (
                    re.search(rf"(?<![\w#])#{x.opp.id}\b", self._route_context)
                    or (len(x.opp.name.strip()) >= 3 and x.opp.name.strip().casefold() in ctx_low)
                )
            ]
            if len(hits) == 1:
                return hits[0]
        return None

    def forget_chat(self) -> None:
        """The chat was cleared: nothing of it is used for the next message either."""
        self._talks, self._talk, self._talk_text, self._recent_turns, self._last_reply = [], None, None, [], ""
        self._last_view, self._last_open, self._route_context, self._offer = None, (), "", None
        self._calendar_context, self._last_opp_id = False, None

    def _says_chinese(self) -> bool:
        return any("一" <= c <= "鿿" for c in self._last_user_text or "")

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
                    body = cleaned or "Hello,\n\n(Drafted via Deskside)"
                first_line = body.splitlines()[0].strip()[:80]
                subject = (first_line if first_line and not first_line.startswith("Hello,")
                           else "Message from Deskside")[:200]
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
        if isinstance(intent_obj, UseConnectorIntent):
            from secretary import mcp_client

            conn = connect(self.db_path)
            try:
                res = await mcp_client.run_connector_query(
                    conn,
                    self.settings,
                    intent_obj.query or self._last_user_text,
                    connector_name=intent_obj.connector_name,
                )
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "message": f"Connector error: {type(exc).__name__}"}
            finally:
                conn.close()
            if res.get("ok"):
                text = f"From {res.get('connector')} ({res.get('tool')}):\n{res.get('output', '')}"
            else:
                text = str(res.get("message") or "Could not query connector.")
            result = IntentExecutionResult(summary_text=text, card_tool_name="", card_payload=res)
            self._remember_turn(self._last_user_text, result.summary_text)
            return result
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
                    row_lk = r["life_kind"] if "life_kind" in r.keys() else "none"
                    if intent_obj.life_kind and row_lk != intent_obj.life_kind:
                        continue
                    items.append({
                        "id": int(r["id"]), "title": r["title"], "course": r["course"], "type": r["type"],
                        "life_kind": row_lk,
                        "due_at": r["due_at"], "previous_due_at": r["previous_due_at"],
                        "time_known": bool(r["time_known"]), "weight": r["weight"],
                        "evidence_quote": r["evidence_quote"],
                    })
                n, days = len(items), intent_obj.window_days
                if self._says_chinese():
                    said = f"未來 {days} 日有 {n} 項。" if n else f"未來 {days} 日冇嘢要做。"
                else:
                    span = "today" if days == 1 else f"in the next {days} days"
                    said = f"{n} {'thing' if n == 1 else 'things'} coming up {span}." if n else f"Nothing is due {span}."
                return IntentExecutionResult(
                    summary_text=said,
                    card_tool_name="render_deadlines_card",
                    card_payload={"window_days": intent_obj.window_days, "items": items},
                    state_snapshot={"upcoming_count": len(items)},
                )

            if isinstance(intent_obj, CalendarIntent):
                asked, draft = self._calendar_draft or (None, None)
                self._calendar_draft = None
                if asked is None or self._now() - asked > timedelta(minutes=10):
                    draft = None
                out = calendar_chat.answer(conn, self.llm, intent_obj.text, zh=any("一" <= c <= "鿿" for c in intent_obj.text),
                                            now=now.astimezone(self.settings.tz), model_ready=self._model_ready(),
                                            recent=self._route_context, draft=draft)
                if out.offer and out.offer["arguments"]["action"] == "add":
                    self._calendar_draft = (self._now(), dict(out.offer["arguments"]["fields"]))
                return out

            if isinstance(intent_obj, WriteHereIntent):
                said = self._write_here(conn, intent_obj)
                return self._text_result(said, "question" if self._page_waits is not None else "write_here")

            if isinstance(intent_obj, RemindBeforeIntent):
                return self._text_result(remind_chat.apply(conn, intent_obj, now=now.astimezone(self.settings.tz)), "remind_before")

            if isinstance(intent_obj, PcCommandIntent):
                if self._last_via.startswith("discord"):  # file names stay on this PC
                    return self._text_result(pc_chat.ON_PC_ONLY[1 if self._says_chinese() else 0], "pc")
                return pc_chat.answer(conn, self.llm, self.settings, intent_obj.text, memory=self._pc_memory,
                                      now=now.astimezone(self.settings.tz))

            if isinstance(intent_obj, SettingWordsIntent):
                return settings_chat.answer(conn, self.llm, self.settings, intent_obj.text, now=now, model_ready=self._model_ready())

            if isinstance(intent_obj, ApplySettingIntent):
                return settings_chat.change(conn, self.settings, intent_obj.name, intent_obj.value, zh=intent_obj.zh, now=now)

            if isinstance(intent_obj, AppHelpIntent):
                zh = any("一" <= c <= "鿿" for c in intent_obj.text)
                text = app_guide.answer(self.llm, intent_obj.text) if self._model_ready() else None
                return self._text_result(text or capabilities_text("zh-HK" if zh else "en", student=user_kind.is_student(conn)),
                                         "app_help")

            if isinstance(intent_obj, ConnectCalendarIntent):
                return self._connect_calendar(conn, intent_obj.link, now)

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
                found = open_opportunities.open_list(conn, now=now.astimezone(self.settings.tz))
                fresh = {s.opp.id for s in found if s.is_new}
                opps = [s.opp for s in found]
                if intent_obj.only_tracked:
                    opps = [o for o in opps if o.status in ("interested", "registered", "submitted")]
                if intent_obj.topic_filter:
                    flt = intent_obj.topic_filter.lower()
                    opps = [o for o in opps if flt in o.name.lower() or flt in (o.organiser or "").lower()]
                cards = [
                    {"id": o.id, "name": o.name, "organiser": o.organiser,
                     "deadline": o.deadline.isoformat() if o.deadline else None,
                     "fit_score": o.fit_score, "status": o.status, "official_url": o.official_url, "is_new": o.id in fresh}
                    for o in opps[:15]
                ]
                return IntentExecutionResult(
                    summary_text=(f"有 {len(cards)} 個機會。" if self._says_chinese() else
                                  f"{len(cards)} {'opportunity' if len(cards) == 1 else 'opportunities'} to look at."),
                    card_tool_name="render_opportunities_card",
                    card_payload={"opportunities": cards},
                )

            if isinstance(intent_obj, PlanStudyIntent):
                plan_id = study_flow.propose(conn, self.settings, now=now, days=intent_obj.horizon_days)
                view = study_flow.plan_view(conn, self.settings, plan_id)
                text = study_flow.plan_text(view)
                n = sum(1 for b in view["blocks"] if b["status"] == "planned")
                short = [i for i in view["items"] if i["shortfall_hours"] > 0]
                if self._says_chinese():
                    summary = (f"未來 {view['horizon_days']} 日冇嘢要交，所以唔使排。" if not view["items"] else
                               f"排咗 {n} 節，未來 {view['horizon_days']} 日一共 {view['total_hours']:g} 小時。"
                               + (f"有 {len(short)} 項未夠時間，睇張卡。" if short else "") + ("啱心水就撳「Add to calendar」。" if n else ""))
                elif not view["items"]:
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

            if isinstance(intent_obj, LectureCommandIntent):
                return self._execute_lecture_command(conn, intent_obj, now)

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

            if isinstance(intent_obj, SetUserKindIntent):
                return self._text_result(
                    user_kind.set_kind(conn, intent_obj.kind, now=now, lang=intent_obj.reply_language), "user_kind")

            if isinstance(intent_obj, AgentStatusIntent):
                return self._text_result(commands.cmd_status(conn, self.settings), "status")

            if isinstance(intent_obj, ShowDigestIntent):
                # the same text as /digest and /weekly; it does not mark the scheduled send as done
                if intent_obj.kind == "weekly":
                    text = commands.cmd_weekly(conn, self.settings, now=now, llm=self.llm, for_discord=False)
                    discord_text = commands.cmd_weekly(conn, self.settings, now=now, llm=self.llm, for_discord=True)
                    return IntentExecutionResult(
                        summary_text=text,
                        card_tool_name="render_status_pill",
                        card_payload={"action": "digest_weekly", "message": text, "discord_message": discord_text},
                    )
                text = commands.cmd_digest(conn, self.settings, now=now, llm=self.llm)
                return self._text_result(text, "digest_daily")

            if isinstance(intent_obj, (ShowOpportunityIntent, MarkInterestedIntent)):
                oid = resolve_opp_id(conn, intent_obj.opp_id, intent_obj.title_hint)
                if oid is None and not intent_obj.opp_id and not intent_obj.title_hint:
                    oid = self._recent_opp_id(conn, now)
                if oid is None:
                    self._ask_which(self._opportunity_choices(conn, intent_obj, now))
                    if isinstance(intent_obj, MarkInterestedIntent) and intent_obj.not_for_me and self._offer:
                        msg = "你想拎走邊個機會？" if self._says_chinese() else "Which opportunity should I take off your list?"
                    else:
                        msg = ("Which opportunity do you mean?" if self._offer else
                               "Which opportunity do you mean? Give its #number from the opportunities list, or its name.")
                    return self._text_result(msg, "opportunity")
                if isinstance(intent_obj, ShowOpportunityIntent):
                    self._last_opp_id = oid
                    return self._text_result(commands.cmd_opp(conn, oid), "opportunity")
                if intent_obj.not_for_me:
                    opp = repo.get_opportunity(conn, oid)
                    if open_opportunities.skip(conn, oid, now=now, tz=self.settings.tz) is None:
                        return self._text_result("I could not take that one off your list.", "opportunity")
                    if self._last_opp_id == oid:
                        self._last_opp_id = None
                    return self._text_result(f"OK. I took {opp.name} off your list. Say undo to bring it back.", "opportunity")
                return self._text_result(commands.cmd_interested(conn, oid, now=now), "interested")

            if isinstance(intent_obj, ShowProfileIntent):
                text = (commands.cmd_portfolio(conn) if intent_obj.kind == "portfolio"
                        else commands.cmd_profile(conn))
                return self._text_result(text, intent_obj.kind)

            if isinstance(intent_obj, GetCourseFileIntent):
                return self._run_course_file(conn, intent_obj, now)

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
                llm = self.llm if self._model_ready() else None
                return self._text_result(self._check_message(conn, intent_obj, llm=llm), "check_message")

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

            if isinstance(intent_obj, UnsubscribeIntent):
                return self._run_unsubscribe_intent(conn, intent_obj, now)

            if isinstance(intent_obj, FriendMessageIntent):
                from secretary.friends.phrases import FriendPhrase, _strip_preview_cue

                body, _ = _strip_preview_cue(intent_obj.message_body)
                return self._handle_friend_phrase(
                    FriendPhrase(
                        kind="ask_ai" if intent_obj.target == "ai" else "relay",
                        friend_name=intent_obj.friend_name,
                        text=body,
                        preview=True,
                    ),
                    self._last_user_text,
                )
            if isinstance(intent_obj, SetFriendRuleIntent):
                from secretary.friends.phrases import FriendPhrase

                return self._handle_friend_phrase(
                    FriendPhrase(
                        kind="set_rule",
                        friend_name=intent_obj.friend_name,
                        topic=intent_obj.topic or "",
                        decision=intent_obj.decision or "",
                        sharing_note=intent_obj.sharing_note or "",
                    ),
                    self._last_user_text,
                )
            if isinstance(intent_obj, GeneralHelpIntent) and intent_obj.topic == "capabilities":
                text = capabilities_text(intent_obj.reply_language, student=user_kind.is_student(conn))
                # the reply bubble already holds the whole list: the card only says so, so it is not shown twice
                return IntentExecutionResult(summary_text=text, card_tool_name="render_help_card",
                                             card_payload={"message": text, "suggestions": [],
                                                           "same_as_reply": True})
            if isinstance(intent_obj, GeneralHelpIntent) and intent_obj.topic == "health":
                from secretary.pipeline import health as health_pipe
                from secretary.store import finance_db

                self._skip_remember_turn = True
                enc_ok, enc_reason = finance_db.health_encryption_ok(self.settings.finance_db_path)
                vault = self.open_vault() if enc_ok else None
                words = health_words.parse(self._last_user_text)
                confirmed, self._health_confirmed = self._health_confirmed, None
                suggestions: list[str] = []
                zh = intent_obj.reply_language == "zh-HK"
                try:
                    if words is None and confirmed is None:
                        text = health_pipe.answer_health_question(
                            vault, self._last_user_text,
                            encrypted_ok=enc_ok, encrypt_reason=enc_reason,
                            lang=intent_obj.reply_language,
                        )
                    elif vault is None:
                        text = enc_reason or ("私人保險庫未開啟，未有儲存任何嘢。" if zh
                                              else "The encrypted vault is closed, so nothing was saved or changed.")
                    else:
                        text, waiting, suggestions = health_typed.chat_reply(
                            vault, words, confirmed, now=now, today=now.astimezone(self.settings.tz).date(), zh=zh)
                        if waiting:
                            self._health_pending = (self._now(), *waiting)
                finally:
                    if vault is not None:
                        vault.close()
                self._health_reply = text
                return IntentExecutionResult(summary_text=text, card_tool_name="render_help_card",
                                             card_payload={"message": text, "suggestions": suggestions,
                                                           "same_as_reply": True})
            if isinstance(intent_obj, GeneralHelpIntent):
                text, suggestions = intent_obj.clarification_prompt, list(intent_obj.suggestions)
                if not user_kind.is_student(conn):
                    text, suggestions = user_kind.plain_reply(text), user_kind.plain_suggestions(suggestions)
                return IntentExecutionResult(
                    summary_text=text,
                    card_tool_name="render_help_card",
                    card_payload={"message": text, "suggestions": suggestions},
                )
            raise TypeError(f"{type(intent_obj).__name__} is not a T0/T1 intent")
        finally:
            conn.close()

    def _run_course_file(
        self, conn: sqlite3.Connection, intent_obj: GetCourseFileIntent, now: datetime
    ) -> IntentExecutionResult:
        from secretary.collectors import canvas_api
        from secretary.pipeline import course_files

        query = course_files.CourseFileQuery(
            course=intent_obj.course,
            week=intent_obj.week,
            kind=intent_obj.kind,
            raw_query=intent_obj.raw_query,
        )
        sites = repo.list_sites(conn, enabled_only=True)
        canvas_sites = [s for s in sites if s.kind == "canvas"]
        other_sites = [s for s in sites if s.kind in ("blackboard", "moodle", "brightspace", "generic")]

        if not self.allow_network:
            msg = "Live course file downloads are off here."
            return IntentExecutionResult(
                summary_text=msg,
                card_tool_name="render_status_pill",
                card_payload={"action": "course_file", "message": msg, "discord_message": msg, "status": "refused"},
            )

        last_outcome: course_files.CourseFileOutcome | None = None
        if canvas_sites:
            try:
                with connect_cdp(self.settings.chrome_cdp_url) as browser:
                    bctx = browser.contexts[0] if browser.contexts else browser.new_context()
                    fetch = canvas_api.playwright_fetcher(bctx)

                    def _file_get(url: str) -> Any:
                        return bctx.request.get(url, max_redirects=0, timeout=30_000, fail_on_status_code=False)

                    for site in canvas_sites:
                        tab = canvas_api.find_site_tab(bctx, (site.allowed_hosts or [""])[0]) if site.allowed_hosts else None
                        fb = canvas_api.page_fetcher(tab) if tab is not None else None
                        outcome = course_files.resolve_and_download_canvas(
                            conn,
                            notes_dir=self.settings.notes_dir,
                            site_name=site.name,
                            base_url=site.start_url,
                            allowed_hosts=site.allowed_hosts,
                            signin_hosts=site.signin_hosts,
                            fetch=fetch,
                            file_get=_file_get,
                            query=query,
                            now=now,
                            page_budget=site.page_budget,
                            time_limit_s=float(site.time_limit_s),
                            fallback_fetch=fb,
                        )
                        last_outcome = outcome
                        if not outcome.fallback_to_agent_loop:
                            return IntentExecutionResult(
                                summary_text=outcome.message,
                                card_tool_name="render_status_pill",
                                card_payload={
                                    "action": "course_file",
                                    "message": outcome.message,
                                    "discord_message": outcome.discord_message,
                                    "status": outcome.status,
                                    "course": outcome.course,
                                    "file_name": outcome.file_name,
                                    "saved_rel": outcome.saved_rel,
                                },
                            )
            except CDPConnectionError:
                msg = "Could not reach Agent Chrome. Start it in Settings, then ask again."
                return IntentExecutionResult(
                    summary_text=msg,
                    card_tool_name="render_status_pill",
                    card_payload={"action": "course_file", "message": msg, "discord_message": msg, "status": "error"},
                )

        fallback_site = (
            other_sites[0]
            if other_sites
            else (
                canvas_sites[0]
                if last_outcome is not None and last_outcome.fallback_to_agent_loop and canvas_sites
                else None
            )
        )
        if fallback_site is not None:
            base_goal = intent_obj.raw_query or f"Find the {intent_obj.kind or 'file'} for {intent_obj.course}"
            goal = f"{base_goal} Use the download tool to save the matching file into my notes folder (do not just click the file link)."
            portal_intent = RunPortalGoalIntent(
                url=fallback_site.start_url,
                goal=goal,
                reply_language="en",
            )
            text, offer, _signin = self._run_portal_goal_full(conn, portal_intent, now, allow_download=True)
            if not text.strip():
                text = course_files.format_not_found_other_site(intent_obj.course).message
            return IntentExecutionResult(
                summary_text=text,
                card_tool_name="render_status_pill",
                card_payload={
                    "action": "course_file",
                    "message": text,
                    "discord_message": phishing.defang_text(text),
                    "status": "fallback",
                    "course": intent_obj.course,
                },
                offer=offer,
            )

        if last_outcome is not None:
            return IntentExecutionResult(
                summary_text=last_outcome.message,
                card_tool_name="render_status_pill",
                card_payload={
                    "action": "course_file",
                    "message": last_outcome.message,
                    "discord_message": last_outcome.discord_message,
                    "status": last_outcome.status,
                    "course": last_outcome.course,
                },
            )
        outcome = course_files.CourseFileOutcome(
            status="no_canvas",
            message=f"No course site is set up to look up files for {intent_obj.course}. Add your school site in Settings first.",
            discord_message=f"No course site is set up to look up files for {intent_obj.course}.",
            course=intent_obj.course,
        )
        return IntentExecutionResult(
            summary_text=outcome.message,
            card_tool_name="render_status_pill",
            card_payload={
                "action": "course_file",
                "message": outcome.message,
                "discord_message": outcome.discord_message,
                "status": outcome.status,
                "course": outcome.course,
            },
        )

    def _undo_last(self, conn: sqlite3.Connection, now: datetime) -> str:
        """'undo that' (T1): the newest undoable change from the last 10 minutes, if the data still matches."""
        uid = undo.latest_undoable(conn, now=now)
        health = self._undo_typed_health(conn, uid, now)
        if health is not None:
            return health
        if uid is None:
            return "There is nothing to undo from the last 10 minutes. Open What I did to undo an older change."
        return undo.undo(conn, uid, now=now).message

    def _undo_typed_health(self, conn: sqlite3.Connection, uid: int | None, now: datetime) -> str | None:
        """Undo a typed health number when it is the newest change. Its history lives in the vault, not here."""
        from secretary.pipeline import health as health_pipe
        from secretary.store import finance_db

        path = self.settings.finance_db_path
        if not path.exists() or not finance_db.health_encryption_ok(path)[0]:
            return None
        vault = self.open_vault()
        if vault is None:
            return None
        try:
            change = health_typed.latest_change(vault, now=now, within=undo.CHAT_WINDOW)
            if change is None:
                return None
            if uid is not None:
                row = conn.execute("SELECT ts FROM undo_entry WHERE id = ?", (uid,)).fetchone()
                if datetime.fromisoformat(row["ts"]) > change[1]:
                    return None
            self._skip_remember_turn = True
            if self._last_via.startswith("discord"):
                return health_pipe.DISCORD_HEALTH_REPLY
            self._health_reply = health_typed.undo_change(vault, change[0], now=now,
                                                          zh=health_pipe.is_zh(self._last_user_text))
            return self._health_reply
        finally:
            vault.close()

    def _run_unsubscribe_intent(self, conn: sqlite3.Connection, intent_obj: UnsubscribeIntent,
                                now: datetime) -> IntentExecutionResult:
        """Owner-requested promo unsubscribe (no approval card; never from model output)."""
        from secretary import promo_cleanup, unsubscribe
        from secretary.agent_loop.runner import OWNER_STOP

        lang = intent_obj.reply_language
        zh = lang == "zh-HK"
        if intent_obj.all_promo:
            todo = [p for p in promo_cleanup.list_promo_senders(conn, now=now, limit=200)
                    if p.rule is None and p.can_skip][:unsubscribe.MAX_BATCH_SENDERS]
            results = []
            for p in todo:
                tok = OWNER_STOP.get()
                if tok is not None and tok.is_cancelled():
                    break
                results.append(promo_cleanup.unsubscribe_sender(
                    conn, p.sender, settings=self.settings, now=now, allow_network=self.allow_network,
                    browser_runner=self._unsubscribe_runner, resolver=self._unsubscribe_resolver,
                ))
            from dataclasses import replace

            safe_results = [replace(r, sender=messages._plain_defanged(r.sender)) for r in results]
            text = unsubscribe.format_batch_reply(results, lang=lang)
            discord_text = messages.fit_message(unsubscribe.format_batch_reply(safe_results, lang=lang))
            minimal = (f"處理咗 {len(results)} 個推廣寄件人。請打開桌面版查看詳情。" if zh else
                       f"Checked {len(results)} promo sender(s). Open the desktop app for details.")
            return IntentExecutionResult(
                summary_text=text,
                card_tool_name="render_status_pill",
                card_payload={"action": "unsubscribe", "message": text, "discord_message": discord_text,
                              "minimal_message": minimal,
                              "results": [r.audit_detail() for r in results]},
            )
        query = intent_obj.sender or ""
        matches = promo_cleanup.match_promo_senders(conn, query, now=now)
        if not matches:
            text = (f"最近 30 日嘅推廣寄件人清單入面搵唔到「{query}」。" if zh else
                    f"I couldn't find '{query}' on your promo senders list from the last 30 days.")
            minimal = "搵唔到對應嘅推廣寄件人。" if zh else "No matching promo sender found."
            return IntentExecutionResult(
                summary_text=text, card_tool_name="render_status_pill",
                card_payload={"action": "unsubscribe", "message": text, "discord_message": messages.esc(text),
                              "minimal_message": minimal},
            )
        if len(matches) > 1:
            names = [m.sender for m in matches[:5]]
            listing = "\n".join(f"• {n}" for n in names)
            safe_listing = "\n".join(f"• {messages.esc(n)}" for n in names)
            head = (f"有 {len(matches)} 個推廣寄件人符合「{query}」，請問你想退訂邊一個？" if zh else
                    f"More than one promo sender matches '{query}'. Which one do you mean?")
            text = f"{head}\n{listing}"
            discord_text = f"{messages.esc(head)}\n{safe_listing}"
            minimal = (f"有 {len(matches)} 個推廣寄件人符合，請打開桌面版選擇。" if zh else
                       f"{len(matches)} promo senders match. Open the desktop app to pick one.")
            return IntentExecutionResult(
                summary_text=text, card_tool_name="render_status_pill",
                card_payload={"action": "unsubscribe", "message": text, "discord_message": discord_text,
                              "minimal_message": minimal},
            )
        res = promo_cleanup.unsubscribe_sender(
            conn, matches[0].sender, settings=self.settings, now=now, allow_network=self.allow_network,
            browser_runner=self._unsubscribe_runner, resolver=self._unsubscribe_resolver,
        )
        from dataclasses import replace

        text = unsubscribe.format_reply(res, lang=lang)
        discord_text = messages.fit_message(
            unsubscribe.format_reply(replace(res, sender=messages._plain_defanged(res.sender)), lang=lang)
        )
        minimal = (f"推廣退訂結果：{res.status}。請打開桌面版查看詳情。" if zh else
                   f"Promo unsubscribe result: {res.status}. Open the desktop app for details.")
        return IntentExecutionResult(
            summary_text=text, card_tool_name="render_status_pill",
            card_payload={"action": "unsubscribe", "message": text, "discord_message": discord_text,
                          "minimal_message": minimal, **res.audit_detail()},
        )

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
        if action_type == "friend_set_rule":
            conn = connect(self.db_path)
            try:
                from secretary import undo
                from secretary.friends import rules as frules

                fid = int(arguments.get("friend_id", 0))
                topic = str(arguments.get("topic") or "").strip()
                decision = str(arguments.get("decision") or "").strip()
                sharing_note = arguments.get("sharing_note")
                has_note = sharing_note is not None and str(sharing_note).strip() != ""
                now = self._now()
                tr = undo.begin(conn, "friend_rule_change", {"friend_id": fid, "topic": topic})
                ok = True
                msgs: list[str] = []
                if topic and decision:
                    ok_r, msg_r = frules.set_rule(conn, fid, topic, decision, now=now)
                    ok = ok and ok_r
                    msgs.append(msg_r)
                if has_note:
                    ok_n, msg_n = frules.set_sharing_note(conn, fid, str(sharing_note), now=now)
                    ok = ok and ok_n
                    msgs.append(msg_n)
                if ok and msgs:
                    conn.commit()
                    repo.audit(
                        conn,
                        "owner",
                        "friend_rule_changed",
                        {"friend_id": fid, "topic": topic, "decision": decision, "has_note": has_note},
                        now=now,
                    )
                    undo.finish(tr, conn, now=now)
                return {"ok": ok and bool(msgs), "message": " ".join(msgs) if msgs else "Nothing changed."}
            finally:
                conn.close()
        if action_type == "friend_send_draft":
            conn = connect(self.db_path)
            vault = self.open_vault()
            try:
                from secretary.friends import send as fsend, service as fservice
                from secretary.friends import store as fstore

                fid = int(arguments.get("friend_id", 0))
                held_id = str(target).split(":", 1)[1] if ":" in str(target) else str(target)
                text = str(arguments.get("text") or "").strip()
                author = "ai" if str(arguments.get("author") or "").lower() == "ai" else "human"
                if author == "ai" and re.search(r"\bmeet\b", text, re.I):
                    ok, mid, st = fservice.propose_meeting(
                        conn, db_key=str(self.db_path), friend_id=fid, question=text,
                        now=self._now(), tz=self.settings.tz, vault=vault,
                    )
                else:
                    ok, mid, st = fsend.send_message(
                        conn, db_key=str(self.db_path), friend_id=fid, author=author, text=text,
                        facts=[], shared_chat_texts=[text] if author == "ai" else None, now=self._now(), vault=vault,
                    )
                ok = ok or (bool(mid) and st == "queued")  # stored and sent later: never ask again, or it goes out twice
                if ok:
                    fstore.update_message_status(conn, held_id, status="approved")
                return {"ok": ok, "message_id": mid, "status": st}
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        if action_type == "friend_group_send_draft":
            conn = connect(self.db_path)
            vault = self.open_vault()
            try:
                from secretary.friends import send as fsend
                from secretary.friends import store as fstore

                gid = int(arguments.get("group_id", 0))
                held_id = str(target).split(":", 1)[1] if ":" in str(target) else str(target)
                text = str(arguments.get("text") or "").strip()
                author = "ai" if str(arguments.get("author") or "").lower() == "ai" else "human"
                ok, mid, st = fsend.send_group_message(
                    conn, db_key=str(self.db_path), group_id=gid, author=author, text=text,
                    facts=[], shared_chat_texts=[text] if author == "ai" else None, now=self._now(), vault=vault,
                )
                ok = ok or (bool(mid) and st == "queued")
                if ok:
                    fstore.update_group_message_status(conn, held_id, status="approved")
                return {"ok": ok, "message_id": mid, "status": st}
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        if action_type == "muse_wake_allow":
            from secretary.friends import ai_room_muse_wake as muse_wake

            email = str(arguments.get("email") or "").strip()
            if (not muse_wake.valid_address(email) or arguments.get("subject") != muse_wake.MUSE_WAKE_SUBJECT
                    or arguments.get("body") != muse_wake.MUSE_WAKE_BODY):
                return {"ok": False, "message": "This card is out of date. Please set it up again."}
            conn = connect(self.db_path)
            try:
                muse_wake.save(conn, email=email, on=True)
                repo.audit(conn, "owner", "muse_wake_allowed", {"via": "signed_t2_card"}, now=self._now())
            finally:
                conn.close()
            return {"ok": True, "message": "Done. Muse gets an email when you write to it and it is not in the chat."}
        if action_type == "ai_room_allow_topic_share":
            conn = connect(self.db_path)
            try:
                from secretary.friends import store as fstore

                gid = int(arguments.get("group_id", 0))
                topic = str(arguments.get("topic") or "").strip()
                rules = fstore.set_ai_group_rule(conn, gid, topic, "share", now=self._now())
                repo.audit(
                    conn,
                    "owner",
                    "ai_room_rule_changed",
                    {"group_id": gid, "topic": topic, "mode": "share", "via": "signed_t2_card"},
                    now=self._now(),
                )
                return {"ok": True, "group_id": gid, "topic": topic, "mode": "share", "rules": rules}
            finally:
                conn.close()
        if action_type in ("ai_room_share_item", "ai_room_send_draft"):
            vault = self.open_vault()
            try:
                from secretary.friends.ai_room import AIRoomManager

                gid = int(arguments.get("group_id", 0))
                text = str(arguments.get("text") or "").strip()
                reply_to = str(arguments.get("reply_to") or "").strip() or None
                held_id = str(target).split(":", 1)[1] if (action_type == "ai_room_send_draft" and ":" in str(target)) else None
                mgr = getattr(self, "ai_room_manager", None)
                if mgr is None:
                    mgr = AIRoomManager(db_path=str(self.db_path), now_fn=self._now, tz=self.settings.tz, llm=self.llm)
                return mgr.post_owner_approved_share(
                    gid,
                    text,
                    source_kind="held_draft" if action_type == "ai_room_send_draft" else "share_item",
                    reply_to=reply_to,
                    held_id=held_id,
                    author="ai" if action_type == "ai_room_send_draft" else "human",
                    vault=vault,
                )
            finally:
                if vault is not None:
                    vault.close()
        if action_type == "save_skill":
            conn = connect(self.db_path)
            try:
                from secretary.skills import store as skill_store

                sid = int(target) if str(target).isdigit() and int(target) > 0 else None
                ok, saved_id, msg = skill_store.save_approved_skill(
                    conn,
                    skill_text=str(arguments.get("skill_text") or ""),
                    expected_sha256=str(arguments.get("sha256") or ""),
                    now=self._now(),
                    skill_id=sid,
                )
                return {"ok": ok, "skill_id": saved_id, "message": msg}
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
        if action_type == "pc_change":
            conn = connect(self.db_path)
            try:
                return pc_chat.execute(conn, arguments, now=self._now())
            finally:
                conn.close()
        if action_type == "calendar_change":
            conn = connect(self.db_path)
            try:
                return calendar_chat.execute(conn, str(target), arguments, now=self._now(), tz=self.settings.tz)
            finally:
                conn.close()
        if action_type == "approve_lecture_host":
            from secretary.lectures import hosts as lecture_hosts, store as lecture_store

            conn = connect(self.db_path)
            try:
                now = self._now()
                host = lecture_hosts.approve_recording_host(conn, str(arguments.get("host") or ""), now=now)
                rec_id = arguments.get("recording_id")
                if isinstance(rec_id, int) or (isinstance(rec_id, str) and rec_id.isdigit()):
                    lecture_store.update_recording_result(conn, int(rec_id), status="pending", now=now)
                return {"ok": True, "host": host, "message": f"Approved recording host {host}."}
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            finally:
                conn.close()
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

    def _execute_lecture_command(self, conn: sqlite3.Connection, intent_obj: LectureCommandIntent,
                                 now: datetime) -> IntentExecutionResult:
        from secretary.lectures import discover as lecture_discover, hosts as lecture_hosts, store as lecture_store

        action = intent_obj.action
        if action == "follow" and intent_obj.course:
            page_url = None
            note = ""
            if intent_obj.url:
                decision = lecture_hosts.check_recording_link(
                    intent_obj.url,
                    site_hosts=lecture_hosts.student_site_hosts(conn),
                    approved_hosts=lecture_hosts.load_approved_hosts(conn),
                )
                if decision.verdict == "allowed":
                    page_url = intent_obj.url
                elif decision.verdict == "ask":
                    note = f" Host {decision.host} is not approved yet — approve it on the card before I check that page."
                else:
                    note = f" Refused link on {decision.host or 'invalid address'} ({decision.reason.replace('_', ' ')})."
            fc = lecture_store.follow_course(conn, intent_obj.course, page_url=page_url, now=now)
            msg = (f"Now following lecture recordings for {fc.course}."
                   + (f" Daily page check set for {fc.page_url}." if fc.page_url
                      else " Add a recording page later or show me with Teach mode.")
                   + note)
            return self._text_result(msg, "lectures")

        if action == "unfollow" and intent_obj.course:
            stopped = lecture_store.unfollow_course(conn, intent_obj.course, now=now)
            code = lecture_store.normalize_course(intent_obj.course)
            msg = (f"Stopped getting transcripts for {code}." if stopped
                   else f"I wasn't following lecture recordings for {code}.")
            return self._text_result(msg, "lectures")

        if action == "list":
            return self._text_result(lecture_store.describe_followed_courses(conn), "lectures")

        if action == "get_transcript" and intent_obj.course:
            delivery = lecture_store.deliver_transcript(
                conn, self.settings, intent_obj.course, week_hint=intent_obj.week_hint, via="chat", now=now,
            )
            return IntentExecutionResult(
                summary_text=delivery.message,
                card_tool_name="render_status_pill",
                card_payload={
                    "action": "lecture_transcript",
                    "course": delivery.course,
                    "week_hint": intent_obj.week_hint,
                    "found": delivery.found,
                    "file_name": delivery.file_name,
                    "size_bytes": delivery.size_bytes,
                    "message": delivery.message,
                },
            )

        outcome = lecture_discover.discover_from_request(
            conn,
            text=self._last_user_text,
            url=intent_obj.url,
            course=intent_obj.course,
            now=now,
        )
        if outcome.needs_host_approval and outcome.host:
            return IntentExecutionResult(
                summary_text=outcome.message,
                card_tool_name="render_status_pill",
                card_payload={
                    "action": "lecture_host_offer",
                    "host": outcome.host,
                    "recording_id": outcome.recording_id,
                    "message": outcome.message,
                },
                offer={
                    "action_type": "approve_lecture_host",
                    "target": f"host:{outcome.host}",
                    "arguments": {"host": outcome.host, "recording_id": outcome.recording_id},
                    "diff_summary": f"Allow lecture recording links on {outcome.host} (https only, read-only).",
                    "question": f"Approve recording host {outcome.host} once?",
                    "approve_label": "Approve host",
                    "cancel_label": "Not now",
                },
            )
        return self._text_result(outcome.message, "lectures")
