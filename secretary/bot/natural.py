"""Plain-words Discord chat: the owner DMs the bot (or @mentions it) and it answers like the
dashboard's Ask chat. It uses the same `UnifiedChatService` and mirrors `chat/agui_stream.py`:
T0/T1 run at once, T2 needs an Approve tap on a signed single-use card, T2S email is never sent
from here (only chat/service.py may reach the sender) and T3 is refused.

Message text is never logged, only intent names and exception type names.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import discord

from secretary.agent_loop.runner import OWNER_STOP, CancellationToken
from secretary.bot import commands, messages
from secretary.bot import send as out
from secretary.bot.buttons import item_view
from secretary.chat.ai_router import asks_about_pasted
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.chat.intents import (
    AskNotesIntent,
    ChangeSettingIntent,
    IntentTier,
    ProhibitedT3Intent,
    detect_explicit_t3_request,
    tier_for_intent,
)
from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.safety.outbound_preview import preview_text
from secretary.safety.personal_detail import contains_hkid_pattern, detect_personal_details
from secretary.safety.approval_token import (
    ApprovalBroker,
    ApprovalError,
    AutomationBiasGuardError,
    ApprovalProposal,
)

log = logging.getLogger("secretary.bot")

MAX_INPUT_CHARS = 2000
RATE_LIMIT_MESSAGES = 10
RATE_LIMIT_WINDOW_S = 60.0
PC_ONLY_SETTINGS = frozenset({"apps_from_phone", "desktop_control_enabled", "desktop_allowed_apps", "ai_chat_apps", "voice_enabled", "use_owner_cursor"})

_TEXT = {
    "clarify": ("Which item do you mean? Give me the course code or the exact title, and I'll stage it for your approval.",
                "你指邊一項？請俾我課程編號或準確標題，我再交俾你批准。"),
    "email": ("Sending email needs the desktop app's Ask chat, so you can check the exact To/Cc/body. "
              "I can draft it here instead — say 'draft it'.",
              "寄電郵要喺桌面版 Ask 對話入面做，咁你先可以核對收件人同內容。我可以喺度幫你起草，同我講「draft it」。"),
    "staged": ("I staged this for your approval. Tap Approve to continue.", "已準備好，請撳 Approve 批准先會執行。"),
    "slow": ("Too many messages in a minute. Try again shortly.", "一分鐘內訊息太多，請稍後再試。"),
    "stopping": ("Stopping. The step under way finishes first, then I'll tell you where I got to.",
                 "停緊。做緊嗰一步完咗就會停，之後話你知做到邊。"),
    "error": ("Something went wrong; check the console.", "出錯了，請查看主控台。"),
    "at_pc": ("Change that in the app on your PC. From Discord I can use the apps you allowed, but not allow more.",
              "呢個設定要喺電腦個 app 度改。經 Discord 我可以用你准咗嘅程式，但唔可以加多啲權限。"),
    "cancelled": ("Cancelled. Nothing was done.", "已取消，沒有做任何事。"),
    "closed": ("This request was cancelled.", "此請求已取消。"),
    "guild": ("I replied in your DMs.", "我已經喺私訊回覆你。"),
    "ids": ("Please don't type ID numbers in Discord; it is a cloud service. Add them in the desktop app's Settings.",
            "請唔好喺 Discord 輸入身份證等號碼，因為 Discord 係雲端服務。請喺桌面版嘅「設定」入面加。"),
    "notes": ("Open the desktop app to search your notes.", "請打開桌面版搜尋你嘅筆記。"),
    "minimal": ("Discord is on minimal detail, so I won't show items here. Open the desktop app to review and approve this.",
                "Discord 而家係精簡模式，唔會喺度顯示項目。請打開桌面版查看同批准。"),
    "pair": ("Hi! To use this bot, open Campus Secretary on your PC and approve this pairing code: {code}. "
             "It works for 15 minutes.",
             "你好！請喺你部電腦打開 Campus Secretary，批准呢個配對碼：{code}。15 分鐘內有效。"),
    "decline": ("Sorry, I only chat with my owner.", "唔好意思，我只會同我嘅主人傾偈。"),
    "form": ("Forms with personal details are filled in the desktop app's Ask chat, so they never leave your PC.",
             "有個人資料嘅表格要喺桌面版 Ask 對話入面填，咁啲資料就唔會離開你部電腦。"),
}


# cards whose body lists mail-derived titles; minimal detail keeps only the code-written summary line
_MAIL_CARDS = {"render_deadlines_card", "render_search_card", "render_opportunities_card", "render_plan_card"}

# status-pill replies that quote mail-derived text (titles, senders, quotes)
_MAIL_ACTIONS = {"digest_daily", "digest_weekly", "opportunity", "interested", "skipped", "audit", "timeline", "done",
                 "snooze", "set_effort", "study_block", "profile", "portfolio", "check_message", "resolve_conflict", "status",
                 "logs", "grades", "unsubscribe", "calendar"}

# T2 cards about the owner's own settings and sites name no mail items, so minimal detail still shows them
_ADMIN_T2 = {"change_setting", "add_site", "edit_site", "remove_site", "save_recipe", "delete_recipe"}

_MASKED_LINK = re.compile(r"\]\s*\(")


def defang(text: str) -> str:
    """Chat replies can carry mail titles (approval cards, 'marked X done', model small talk) that
    were written for the dashboard's textContent. Discord would render them, so break masked links
    ([text](url)) and @mentions while keeping the bot's own **bold** formatting."""
    return _MASKED_LINK.sub("]​(", text).replace("@", "@​")


NO_MENTIONS = discord.AllowedMentions.none()

_STOP_WORDS = frozenset(("stop", "stop it", "stop that", "stop now", "please stop", "cancel", "cancel it", "cancel that",
                         "停", "停止", "停手", "停低", "快停", "取消", "唔好做", "唔好做啦", "别做了", "停下"))


def is_stop_word(text: str) -> bool:
    """The whole message is a stop order. "stop reminding me about the quiz" is a request, not this."""
    return " ".join(text.lower().split()).strip(" .!。！~") in _STOP_WORDS


def say(key: str, lang: str) -> str:
    en, zh = _TEXT[key]
    return zh if lang == "zh-HK" else en


@dataclass
class Reply:
    text: str
    view: discord.ui.View | None = None
    file: tuple[bytes, str] | None = None


class RateLimiter:
    """At most `limit` messages per `window_s` seconds, for the one owner."""

    def __init__(self, limit: int = RATE_LIMIT_MESSAGES, window_s: float = RATE_LIMIT_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self._stamps: deque[float] = deque()

    def allow(self) -> bool:
        now = self.clock()
        while self._stamps and now - self._stamps[0] > self.window_s:
            self._stamps.popleft()
        if len(self._stamps) >= self.limit:
            return False
        self._stamps.append(now)
        return True


def _local_when(iso: str | None, tz: Any) -> str:
    if not iso:
        return "no date"
    return datetime.fromisoformat(iso).astimezone(tz).strftime("%a %d %b %H:%M")


def render_result(result: IntentExecutionResult, settings: Settings) -> tuple[str, list[int]]:
    """Plain text for a T0/T1 result, plus the item ids it lists (for the Done/Calendar buttons)."""
    payload = result.card_payload
    name = result.card_tool_name
    esc = messages.esc
    if name == "render_deadlines_card":
        items = payload.get("items", [])
        if not items:
            return result.summary_text, []
        lines = [result.summary_text]
        for it in items[:15]:
            course = f" ({esc(it['course'])})" if it.get("course") else ""
            moved = " · 🔄 moved" if it.get("previous_due_at") else ""
            lines.append(f"• **{esc(it['title'])}**{course} — {_local_when(it.get('due_at'), settings.tz)}{moved} · #{it['id']}")
        return "\n".join(lines), [int(it["id"]) for it in items[:15]]
    if name == "render_search_card":
        hits = payload.get("hits", [])
        lines = [result.summary_text]
        lines += [f"• **{esc(h['title'])}** · #{h['id']}" for h in hits[:10] if not h.get("suspicious")]
        return "\n".join(lines), [int(h["id"]) for h in hits[:5] if not h.get("suspicious")]
    if name == "render_opportunities_card":
        cards = payload.get("opportunities", [])
        lines = [result.summary_text]
        for o in cards:
            fit = f"[fit {int(o['fit_score'] * 100)}%] " if o.get("fit_score") is not None else ""
            lines.append(f"• #{o['id']} {fit}**{esc(o['name'])}** (status: {o['status']})")
        return "\n".join(lines), []
    if name == "render_plan_card":
        return str(payload.get("markdown") or result.summary_text), []
    if name == "render_finance_card":
        return result.summary_text + " Open the desktop app for the details.", []
    if name == "render_notes_card":  # never carries note text to Discord (the caller refuses first)
        return say("notes", "en"), []
    if name == "render_compliance_card":
        return result.summary_text + " Open the desktop app for the full report.", []
    return str(payload.get("message") or result.summary_text), []


class ApprovalView(discord.ui.View):
    """Approve / Cancel for one staged T2 action. Owner-only; expires with the token."""

    def __init__(self, handler: "NaturalChat", proposal: ApprovalProposal, lang: str,
                 labels: tuple[str, str] = ("Approve", "Cancel")) -> None:
        super().__init__(timeout=handler.broker.ttl_seconds)
        self.handler, self.proposal, self.lang = handler, proposal, lang
        self.cancelled = False
        self.ack_next = False  # set after the broker asked for a second, deliberate tap
        self.message: Any = None
        approve = discord.ui.Button(label=labels[0], style=discord.ButtonStyle.success)
        cancel = discord.ui.Button(label=labels[1], style=discord.ButtonStyle.secondary)
        approve.callback = self.on_approve  # type: ignore[method-assign]
        cancel.callback = self.on_cancel  # type: ignore[method-assign]
        self.add_item(approve)
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if commands.is_owner(interaction.user.id, self.handler.settings):
            return True
        log.warning("Rejected approval tap from non-owner user id %s", interaction.user.id)
        await out.reply(self.handler.settings, interaction, "Not authorised.", fixed=True, ephemeral=True)
        return False

    def _disable(self) -> None:
        for child in self.children:
            child.disabled = True  # type: ignore[attr-defined]

    async def on_timeout(self) -> None:
        self._disable()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except Exception as exc:  # noqa: BLE001 - best effort
                log.info("could not disable expired card: %s", type(exc).__name__)

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        self.cancelled = True
        self.handler.broker.decline(self.proposal.token_id)
        self._disable()
        await interaction.response.edit_message(view=self)
        await out.followup(self.handler.settings, interaction, say("cancelled", self.lang), fixed=True)

    async def on_approve(self, interaction: discord.Interaction) -> None:
        if self.cancelled:
            await out.reply(self.handler.settings, interaction, say("closed", self.lang), fixed=True, ephemeral=True)
            return
        p = self.proposal
        try:
            verified = self.handler.broker.verify_and_consume(
                token_id=p.token_id, signature=p.signature, action_type=p.action_type, target=p.target,
                arguments=p.arguments, diff_acknowledged=self.ack_next)
        except AutomationBiasGuardError as exc:
            self.ack_next = True  # the next tap is the deliberate second one
            await out.reply(self.handler.settings, interaction, f"{exc} Tap Approve again to confirm.", ephemeral=True)
            return
        except ApprovalError as exc:
            self._disable()
            await interaction.response.edit_message(view=self)
            await out.followup(self.handler.settings, interaction, f"Not done: {exc}", allowed_mentions=NO_MENTIONS)
            return
        self._disable()
        await interaction.response.edit_message(view=self)
        arguments = dict(verified.arguments)  # the server's signed copy
        if verified.action_type in ("export_study_plan", "forget_data", "save_lesson"):
            arguments["approval_token_id"] = verified.token_id
        try:
            with self.handler.stoppable():  # the task goes on after this step, so "stop" must reach it
                outcome = await self.handler.chat.execute_approved_t2(verified.action_type, verified.target, arguments)
        except Exception as exc:  # noqa: BLE001 - type only: messages may hold private text
            log.error("approved action failed: %s", type(exc).__name__)
            await out.followup(self.handler.settings, interaction, say("error", self.lang), fixed=True)
            return
        reply = outcome_reply(outcome)
        if reply.file is not None:
            await out.followup(self.handler.settings, interaction, reply.text,
                               file=discord.File(io.BytesIO(reply.file[0]), filename=reply.file[1]),
                               allowed_mentions=NO_MENTIONS)
        else:
            await out.followup(self.handler.settings, interaction, reply.text, allowed_mentions=NO_MENTIONS)
        if outcome.get("next_card"):  # the task stopped at another step that changes something: its own card
            offer = outcome["next_card"]
            nxt = self.handler.broker.propose(action_type=str(offer["action_type"]), target=str(offer["target"]),
                                              arguments=dict(offer["arguments"]), diff_summary=str(offer["diff_summary"]))
            prev = await self.handler.chat.preview_t2(nxt.action_type, nxt.target, nxt.arguments)
            await out.followup(self.handler.settings, interaction,
                               messages.fit_message(f"{defang(nxt.diff_summary)}\n\n{preview_text(prev)}"),
                               view=ApprovalView(self.handler, nxt, self.lang), allowed_mentions=NO_MENTIONS)


class SignInView(discord.ui.View):
    """The sign-in hand-off in Discord: open the sign-in page in Agent Chrome on the owner's PC, then "I've signed
    in" hands back (the agent checks before it carries on), or Cancel. Owner-only; nothing is typed for him."""

    def __init__(self, handler: "NaturalChat", payload: dict[str, Any], lang: str) -> None:
        from secretary.chat.service import SIGNIN_TTL_S

        super().__init__(timeout=SIGNIN_TTL_S)
        self.handler, self.sid, self.lang = handler, str(payload.get("id") or ""), lang
        self.done_text = str(payload.get("done_text") or "I've signed in")
        self.cancel_text = str(payload.get("cancel_text") or "cancel sign in")
        for label, style, cb in ((str(payload.get("open_label") or "Open sign-in page"), discord.ButtonStyle.primary,
                                  self.on_open),
                                 (str(payload.get("done_label") or "I've signed in"), discord.ButtonStyle.success,
                                  self.on_done),
                                 (str(payload.get("cancel_label") or "Cancel"), discord.ButtonStyle.secondary,
                                  self.on_cancel)):
            b = discord.ui.Button(label=label[:80], style=style)
            b.callback = cb  # type: ignore[method-assign]
            self.add_item(b)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if commands.is_owner(interaction.user.id, self.handler.settings):
            return True
        await out.reply(self.handler.settings, interaction, "Not authorised.", fixed=True, ephemeral=True)
        return False

    async def on_open(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        res = await asyncio.to_thread(self.handler.chat.open_signin, self.sid)
        await out.followup(self.handler.settings, interaction, defang(str(res.get("message") or "")),
                           allowed_mentions=NO_MENTIONS)

    async def _say(self, interaction: discord.Interaction, text: str) -> None:
        for child in self.children:
            child.disabled = True  # type: ignore[attr-defined]
        await interaction.response.edit_message(view=self)
        reply = await self.handler.respond(text)  # the same words the owner could type
        kw: dict[str, Any] = {"allowed_mentions": NO_MENTIONS}
        if reply.view is not None:
            kw["view"] = reply.view
        await out.followup(self.handler.settings, interaction, reply.text, **kw)

    async def on_done(self, interaction: discord.Interaction) -> None:
        await self._say(interaction, self.done_text)

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        await self._say(interaction, self.cancel_text)


def outcome_reply(outcome: dict[str, Any]) -> Reply:
    """The .ics as a file, a draft as the code block cmd_draft already built, else the message."""
    # a draft is a code block the owner copies, so it is left byte-exact; everything else is defanged
    text = str(outcome.get("draft") or defang(str(outcome.get("message") or ("Done." if outcome.get("ok") else "Not done."))))
    b64 = outcome.get("ics_base64")
    if b64:
        try:
            return Reply(messages.fit_message(text), file=(base64.b64decode(b64), str(outcome.get("filename") or "calendar.ics")))
        except (binascii.Error, ValueError):
            pass
    return Reply(messages.fit_message(text))


class NaturalChat:
    """Turns one owner message into a Reply (text, optional buttons or file)."""

    def __init__(self, settings: Settings, chat: UnifiedChatService) -> None:
        self.settings = settings
        self.chat = chat
        self.broker = ApprovalBroker(policy_version=settings.policy_version, on_decision=self._on_decision)
        self._running: set[CancellationToken] = set()

    def _on_decision(self, decision: str, card: ApprovalProposal) -> None:
        from secretary.safety import approval_history
        from secretary.store.db import connect

        conn = connect(self.settings.db_path)
        try:
            approval_history.record(conn, decision, card.action_type, card.diff_summary, now=datetime.now(self.settings.tz), via="discord")
        finally:
            conn.close()

    @contextmanager
    def stoppable(self) -> Iterator[None]:
        """While this is open, `stop_running` stops the agent loops started inside it."""
        token = CancellationToken()
        self._running.add(token)
        before = OWNER_STOP.set(token)
        try:
            yield
        finally:
            OWNER_STOP.reset(before)
            self._running.discard(token)

    def stop_running(self) -> bool:
        """Stop what is being worked on now. False when nothing is."""
        running = [t for t in self._running if not t.is_cancelled()]
        for token in running:
            token.cancel()
        return bool(running)

    def _minimal(self) -> bool:
        from secretary.store.db import connect

        conn = connect(self.settings.db_path)
        try:
            return messages.detail_level(conn, self.settings) == "minimal"
        finally:
            conn.close()

    def _minimal_counts(self, status: bool = False) -> str:
        from secretary.store.db import connect

        conn = connect(self.settings.db_path)
        try:
            if status:
                return messages.build_minimal_status(conn)
            return messages.build_minimal_summary(conn, now=datetime.now(self.settings.tz))
        finally:
            conn.close()

    async def respond(self, user_text: str) -> Reply:
        from secretary.pipeline import health as health_pipe

        if health_pipe.is_health_question(user_text):
            return Reply(health_pipe.DISCORD_HEALTH_REPLY)
        with self.stoppable():
            reply = await self._respond(user_text)
        reply.text = defang(reply.text)
        self.chat.note_chat_turn(user_text, reply.text)
        return reply

    async def _respond(self, user_text: str) -> Reply:
        # Sensitive details are never typed here: Discord is a cloud service. Nothing is saved or routed.
        if contains_hkid_pattern(user_text) or detect_personal_details(user_text) is not None:
            lang = "zh-HK" if any("一" <= c <= "鿿" for c in user_text) else "en"
            return Reply(say("ids", lang))
        from secretary.pipeline import calendar_sync
        from secretary.pipeline import health as health_pipe

        if calendar_sync.find_link(user_text) is not None:  # the link works like a key, and Discord keeps messages
            return Reply("Please don't send calendar links in Discord. Delete that message, then paste the link in the desktop app.")
        if health_pipe.is_health_question(user_text):
            return Reply(health_pipe.DISCORD_HEALTH_REPLY)
        envelope = None if asks_about_pasted(user_text) else detect_explicit_t3_request(user_text)
        if envelope is None:
            envelope = await self.chat.parse_intent(user_text, via="discord_dm")
        parsed, lang = envelope.parsed, envelope.reply_language
        tier = tier_for_intent(parsed)
        log.info("natural-language intent: %s", parsed.intent)

        if tier == IntentTier.T3_BLOCKED and not self.chat.should_use_agent_loop(user_text, envelope):
            if not isinstance(parsed, ProhibitedT3Intent):
                raise TypeError("T3 tier without a ProhibitedT3Intent")
            return Reply(f"Blocked ({parsed.attempted_action}): {parsed.safe_t2_alternative}")

        if tier == IntentTier.T2S_SEND:
            return Reply(say("email", lang))  # never sent from Discord

        if isinstance(parsed, ChangeSettingIntent) and parsed.name in PC_ONLY_SETTINGS:
            return Reply(say("at_pc", lang))  # who may control this PC is decided at this PC
        if tier == IntentTier.T2_APPROVAL:
            if parsed.intent not in _ADMIN_T2 and await asyncio.to_thread(self._minimal):
                # a card names items from mail: review it in the app
                return Reply(say("minimal", lang))
            target = await self.chat.resolve_t2_target(parsed)
            if not target:
                clarify_fn = getattr(self.chat, "clarify_t2_target", None)
                custom = await clarify_fn(parsed, user_text, "") if clarify_fn is not None else None
                return Reply(messages.fit_message(defang(custom)) if custom else say("clarify", lang))
            intent_dict = parsed.model_dump()
            intent_dict.update(await self.chat.bind_t2_arguments(parsed, target))
            diff = await self.chat.describe_t2_target(parsed, target)
            proposal = self.broker.propose(action_type=parsed.intent, target=target,
                                           arguments=intent_dict, diff_summary=diff)
            prev = await self.chat.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
            return Reply(f"{say('staged', lang)}\n\n{messages.fit_message(proposal.diff_summary, 1500)}"
                         f"\n\n{preview_text(prev)}",
                         view=ApprovalView(self, proposal, lang))

        if isinstance(parsed, AskNotesIntent):
            # Notes can be personal and Discord is a cloud service: no search, no snippet, no answer here by
            # default. NOTES_IN_DISCORD=true shows file name and location only (found by code, no model).
            if not self.settings.notes_in_discord:
                return Reply(say("notes", lang))
            text = await asyncio.to_thread(self.chat.notes_locations_text, parsed.question)
            return Reply(messages.fit_message(text))

        if self.chat.should_use_agent_loop(user_text, envelope):
            if await asyncio.to_thread(self._minimal):
                return Reply(say("minimal", lang))
            import uuid

            result = await self.chat.run_agent_loop_for_chat(user_text, f"dc_{uuid.uuid4().hex[:8]}", via="discord")
            steps = result.card_payload.get("steps") if isinstance(result.card_payload, dict) else []
            step_line = ""
            if steps:
                parts = [f"{s.get('step')}. {s.get('tool')} ({s.get('status')})" for s in steps[:6]]
                step_line = "Steps: " + " · ".join(parts) + "\n\n"
            body = defang(step_line + result.summary_text)
            if result.offer and result.offer.get("action_type") == "agent_loop_step":
                offer = result.offer
                proposal = self.broker.propose(action_type="agent_loop_step", target=str(offer["target"]),
                                               arguments=dict(offer["arguments"]), diff_summary=str(offer["diff_summary"]))
                prev = await self.chat.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
                return Reply(
                    messages.fit_message(f"{body}\n\n{preview_text(prev)}"),
                    view=ApprovalView(self, proposal, lang,
                                      labels=(str(offer.get("approve_label") or "Approve"),
                                              str(offer.get("cancel_label") or "Cancel"))),
                )
            return Reply(messages.fit_message(body))

        result = await self.chat.execute_safe_intent(parsed)
        pill_action = str(result.card_payload.get("action") or "") if isinstance(result.card_payload, dict) else ""
        if result.offer and result.offer.get("action_type") == "browser_step":
            # A browser step that waits for the owner: the same signed card as in the app. Page labels are
            # defanged; in minimal detail the card stays in the app.
            if await asyncio.to_thread(self._minimal):
                return Reply(messages.fit_message(defang(result.summary_text) + " " + say("minimal", lang)))
            offer = result.offer
            proposal = self.broker.propose(action_type="browser_step", target=str(offer["target"]),
                                           arguments=dict(offer["arguments"]), diff_summary=str(offer["diff_summary"]))
            card = f"{defang(str(offer['question']))}\n{defang(proposal.diff_summary)}"
            return Reply(messages.fit_message(f"{defang(result.summary_text)}\n\n{card}"),
                         view=ApprovalView(self, proposal, lang,
                                           labels=(str(offer["approve_label"]), str(offer["cancel_label"]))))
        if pill_action == "digest_weekly":
            # Discord leaves grades out unless `weekly_grades` is on; minimal mode shows only the count.
            if await asyncio.to_thread(self._minimal):
                def _min_weekly() -> str:
                    from secretary.pipeline import weekly_review as _wr
                    from secretary.store.db import connect

                    conn = connect(self.settings.db_path)
                    try:
                        return messages.build_minimal_weekly(
                            conn,
                            now=datetime.now(self.settings.tz),
                            tz=self.settings.tz,
                            show_grades=_wr.weekly_grades_enabled(conn, self.settings),
                        )
                    finally:
                        conn.close()

                return Reply(await asyncio.to_thread(_min_weekly))
            return Reply(messages.fit_message(defang(str(result.card_payload.get("discord_message") or result.summary_text))))
        if pill_action == "course_file":
            # On Discord, give only the file name and say it is on the PC (never a local path).
            if await asyncio.to_thread(self._minimal):
                return Reply(say("minimal", lang))
            return Reply(messages.fit_message(defang(str(result.card_payload.get("discord_message") or result.summary_text))))
        if pill_action == "lecture_transcript":
            from secretary.lectures import store as lecture_store
            from secretary.store.db import connect as _db_connect

            def _load_delivery():
                c = _db_connect(self.settings.db_path)
                try:
                    return lecture_store.deliver_transcript(
                        c,
                        self.settings,
                        str(result.card_payload.get("course") or ""),
                        week_hint=result.card_payload.get("week_hint"),
                        via="discord",
                        now=self.chat._now(),
                    )
                finally:
                    c.close()

            delivery = await asyncio.to_thread(_load_delivery)
            if delivery.attach_discord and delivery.file_path is not None and delivery.file_name:
                data = await asyncio.to_thread(delivery.file_path.read_bytes)
                return Reply(messages.fit_message(defang(delivery.message)), file=(data, delivery.file_name))
            return Reply(messages.fit_message(defang(delivery.message)))
        if pill_action == "lecture_host_offer" and result.offer:
            offer = result.offer
            proposal = self.broker.propose(
                action_type="approve_lecture_host",
                target=str(offer["target"]),
                arguments=dict(offer["arguments"]),
                diff_summary=str(offer["diff_summary"]),
            )
            card = f"{defang(str(offer['question']))}\n{defang(proposal.diff_summary)}"
            return Reply(
                messages.fit_message(f"{defang(result.summary_text)}\n\n{card}"),
                view=ApprovalView(
                    self,
                    proposal,
                    lang,
                    labels=(str(offer["approve_label"]), str(offer["cancel_label"])),
                ),
            )
        if pill_action == "explain":
            # Titles and quotes in the answer came from mail: Discord gets the defanged text, or the rule only
            key = "minimal_message" if await asyncio.to_thread(self._minimal) else "discord_message"
            return Reply(messages.fit_message(str(result.card_payload.get(key) or result.summary_text)))
        if pill_action == "unsubscribe":
            key = "minimal_message" if await asyncio.to_thread(self._minimal) else "discord_message"
            return Reply(messages.fit_message(str(result.card_payload.get(key) or result.summary_text)))
        if pill_action in ("correction", "lessons"):
            # A correction names a mail: Discord gets the defanged text, or no title at all in minimal detail.
            minimal = await asyncio.to_thread(self._minimal)
            key = "minimal_message" if minimal else "discord_message"
            text = str(result.card_payload.get(key) or result.summary_text)
            if result.offer and not minimal:
                # The lesson card: the same signed approval as in the desktop chat; nothing is saved until a tap.
                offer = result.offer
                proposal = self.broker.propose(action_type="save_lesson", target=str(offer["correction_id"]),
                                               arguments=dict(offer["arguments"]), diff_summary=str(offer["diff_summary"]))
                prev = await self.chat.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
                card = f"{defang(str(offer['question']))}\n\n{preview_text(prev)}"
                return Reply(messages.fit_message(f"{text}\n\n{card}"),
                             view=ApprovalView(self, proposal, lang, labels=("Yes, remember", "Just this once")))
            if result.offer:  # minimal detail: the lesson names a sender and a subject, so it is offered in the app
                text += " " + say("minimal", lang)
            return Reply(messages.fit_message(text))
        mail_reply = (result.card_tool_name in _MAIL_CARDS
                      or (result.card_tool_name == "render_status_pill" and pill_action in _MAIL_ACTIONS))
        if mail_reply and await asyncio.to_thread(self._minimal):
            # minimal detail: the summary line is built from counts; the list of titles stays in the app
            if result.card_tool_name == "render_status_pill":  # the text itself holds titles: counts instead
                return Reply(await asyncio.to_thread(self._minimal_counts, pill_action == "status"))
            return Reply(messages.fit_message(result.summary_text + " " + messages.OPEN_APP))
        if result.card_tool_name == "render_signin_card":  # paused for the owner's own sign-in
            return Reply(messages.fit_message(defang(result.summary_text)),
                         view=SignInView(self, dict(result.card_payload), lang))
        if pill_action in ("calendar", "setting") and result.offer:
            offer = result.offer
            proposal = self.broker.propose(action_type=offer["action_type"], target=offer["target"],
                                           arguments=dict(offer["arguments"]), diff_summary=offer["diff_summary"])
            return Reply(messages.fit_message(defang(f"{result.summary_text}\n\n{offer['diff_summary']}")),
                         view=ApprovalView(self, proposal, lang))
        text, ids = render_result(result, self.settings)
        return Reply(messages.fit_message(text), view=item_view(ids))
