"""Thin Discord wiring: owner-only slash commands, urgent alerts, daily digest and weekly review.

All logic lives in bot/commands.py and bot/messages.py; blocking work (SQLite + LLM + network)
runs in a worker thread with its own connection. Never log the token, email bodies or cookies.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import logging
import time
from typing import Callable

import discord
from discord import app_commands
from discord.ext import tasks

from secretary import requestlog
from secretary import promo_cleanup
from secretary.bot import commands, messages, pairing
from secretary.bot import send as out
from secretary.bot.action_buttons import ActionButton, action_view
from secretary.bot.buttons import FixDateModal, ItemButton, MessageButton, item_view, question_view
from secretary.bot.messages import detail_level, fit_message
from secretary.bot.natural import MAX_INPUT_CHARS, NO_MENTIONS, NaturalChat, RateLimiter, is_stop_word, say
from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.llm import on_demand, vision
from secretary.llm.client import JsonLLM, server_status
from secretary.llm.factory import make_llm
from secretary.collectors.notes_cortex import sync_notes
from secretary.pipeline.collect import collect_all, read_waiting
from secretary.safety import egress
from secretary.store import repo
from secretary.store.db import connect

log = logging.getLogger("secretary.bot")

COMMAND_NAMES = (
    "planexport",
    "timetable",
    "studydone",
    "effort",
    "studyprefs",
    "today",
    "week",
    "digest",
    "weekly",
    "done",
    "pause",
    "resume",
    "status",
    "opps",
    "opp",
    "scout",
    "plan",
    "snooze",
    "draft",
    "profile",
    "portfolio",
    "routine",
    "interests",
    "skipped",
    "interested",
    "search",
    "audit",
    "export",
    "sites",
)
NOT_AUTHORISED = "Not authorised."
READ_LEAD = dt.timedelta(minutes=20)  # the AI reads what is waiting this long before the digest
READ_RETRY = dt.timedelta(minutes=15)  # the graphics card was busy: look again after this
SETTLE_S = 600.0  # after the bot starts (often Windows sign-in), leave the PC alone this long before loading the AI
ALERT_QUIET_MIN = 5  # alerts wait while the owner has written to the bot in the last few minutes


def _is_pdf_attachment(attachment) -> bool:
    """A PDF by its declared type or name; the file itself is never fetched."""
    ctype = str(getattr(attachment, "content_type", "") or "").lower()
    name = str(getattr(attachment, "filename", "") or "").lower()
    return ctype.startswith("application/pdf") or name.endswith(".pdf")


class SecretaryBot(discord.Client):
    def __init__(self, settings: Settings, llm: JsonLLM, *,
                 now_fn: Callable[[], dt.datetime] | None = None) -> None:
        intents = discord.Intents.none()
        intents.guilds = True  # no privileged intents
        intents.dm_messages = True  # plain-words DMs; message_content stays off (DMs and @mentions still carry text)
        intents.guild_messages = True  # so an @mention in a server reaches on_message
        super().__init__(intents=intents)
        self.settings = settings
        self.llm = llm
        self._now = now_fn or (lambda: dt.datetime.now(settings.tz))
        self._sleep = asyncio.sleep
        self.tree = app_commands.CommandTree(self)
        self._register_commands()
        self.chat = UnifiedChatService(settings.db_path, settings, llm=llm)  # the dashboard's own router
        self.natural = NaturalChat(settings, self.chat)
        self._rate = RateLimiter()
        self._rate_notified = False
        self._last_owner_message: float | None = None

        # The AI is loaded only when there is work (secretary/llm/on_demand.py, docs/BACKGROUND_SPEC.md)
        self._reading = asyncio.Lock()  # one collect or read at a time
        self._proactive_lock = asyncio.Lock()  # serialize proactive sends across collect & digest ticks
        self._started = time.monotonic()
        self._read_after: dt.datetime | None = None
        self._left_unread = 0  # messages the last read could not finish: not tried again until there is a new one

        async def read_body() -> None:
            await self._guarded("read", self._read_tick)

        async def collect_body() -> None:
            await self._guarded("collect", self._collect_tick)

        async def digest_body() -> None:
            await self._guarded("digest", self._digest_tick)

        async def watch_body() -> None:
            await self._guarded("watch", self._watch_tick)

        self.collect_loop = tasks.loop(minutes=settings.collect_interval_min)(collect_body)
        # Watches the owner approved (secretary/watch.py): each has its own interval; this only looks for due ones.
        self.watch_loop = tasks.loop(minutes=5)(watch_body)
        self.read_loop = tasks.loop(minutes=1)(read_body)
        # Checks every minute so a /routine change applies without a restart.
        self.digest_loop = tasks.loop(minutes=1)(digest_body)

    # ---- slash commands -------------------------------------------------
    def _minimal_reply(self, conn, now, *, acted: bool) -> str | None:
        """In minimal mode the counts-only reply that replaces a mail-derived one; None in full mode."""
        if detail_level(conn, self.settings) != "minimal":
            return None
        lead = "Request handled. " if acted else ""
        return lead + messages.build_minimal_summary(conn, now=now)

    async def _is_minimal(self) -> bool:
        def check() -> bool:
            conn = connect(self.settings.db_path)
            try:
                return detail_level(conn, self.settings) == "minimal"
            finally:
                conn.close()

        return await asyncio.to_thread(check)

    async def _run_owner_command(self, interaction: discord.Interaction, fn: Callable, *,
                                 mail: str | None = None) -> None:
        """Owner check, then fn(conn, now) in a worker thread on a fresh connection.

        mail: "read" = the reply shows mail-derived text, "act" = it changes something and names an item,
        "status" = status; in minimal detail mode all three answer with counts only (docs/PRIVACY_PROOF_SPEC.md A3)."""
        if not commands.is_owner(interaction.user.id, self.settings):
            log.warning("Rejected command from non-owner user id %s", interaction.user.id)
            await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)  # the work may outlast Discord's 3 s limit
        now = self._now()
        db_path = self.settings.db_path
        command_name = getattr(getattr(interaction, "command", None), "name", None) or "command"

        def work() -> str:
            conn = connect(db_path)
            try:
                requestlog.log(conn, "discord_command", f"/{command_name}", command_name, now=now)
                if mail is not None and detail_level(conn, self.settings) == "minimal":
                    if mail == "status":
                        return messages.build_minimal_status(conn)
                    if mail == "act":
                        fn(conn, now)  # the change still happens; only the reply is reduced
                    return self._minimal_reply(conn, now, acted=mail == "act") or ""
                return fn(conn, now)
            finally:
                conn.close()

        try:
            text = fit_message(await asyncio.to_thread(work))
        except Exception as e:  # noqa: BLE001 - log the type only: messages may hold private text
            log.error("command failed: %s", type(e).__name__)
            text = "Something went wrong; check the console."
        await out.followup(self.settings, interaction, text, ephemeral=True)

    def _register_commands(self) -> None:
        s = self.settings
        run = self._run_owner_command

        def deco(fn):
            fn = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(fn)
            return app_commands.allowed_installs(guilds=True, users=True)(fn)

        @self.tree.command(name="today", description="What is due today")
        @deco
        async def today(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_today(c, s, now=now), mail="read")

        @self.tree.command(name="week", description="What is due in the next 7 days")
        @deco
        async def week(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_week(c, s, now=now), mail="read")

        @self.tree.command(name="digest", description="Send the daily digest now")
        @deco
        async def digest(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_digest(c, s, now=now, llm=self.llm), mail="read")

        @self.tree.command(name="weekly", description="Send the Sunday weekly review now")
        @deco
        async def weekly(interaction: discord.Interaction):
            def _weekly_for_discord(c, now):
                from secretary.pipeline import weekly_review as _wr

                show_grades = _wr.weekly_grades_enabled(c, s)
                if detail_level(c, s) == "minimal":
                    return messages.build_minimal_weekly(c, now=now, tz=s.tz, show_grades=show_grades)
                return commands.cmd_weekly(c, s, now=now, llm=self.llm, for_discord=True)

            await run(interaction, _weekly_for_discord, mail="read")

        @self.tree.command(name="done", description="Mark an item as done")
        @app_commands.describe(item_id="The #number shown next to the item")
        @deco
        async def done(interaction: discord.Interaction, item_id: int):
            await run(interaction, lambda c, now: commands.cmd_done(c, item_id, now=now), mail="act")

        @self.tree.command(name="pause", description="Stop collectors and alerts")
        @deco
        async def pause(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_pause(c, now=now))

        @self.tree.command(name="resume", description="Restart collectors and alerts")
        @deco
        async def resume(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_resume(c, now=now))

        @self.tree.command(name="status", description="Show agent status")
        @deco
        async def status(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_status(c, s), mail="status")

        @self.tree.command(name="opps", description="List discovered opportunities")
        @deco
        async def opps(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_opps(c, now=now), mail="read")

        @self.tree.command(name="opp", description="View detailed opportunity card")
        @app_commands.describe(opp_id="The opportunity ID")
        @deco
        async def opp(interaction: discord.Interaction, opp_id: int):
            await run(interaction, lambda c, now: commands.cmd_opp(c, opp_id), mail="read")

        @self.tree.command(name="scout", description="Read an opportunity link and fill its card")
        @app_commands.describe(opp_id="The opportunity # from /opps")
        @deco
        async def scout(interaction: discord.Interaction, opp_id: int):
            if not commands.is_owner(interaction.user.id, s):
                log.warning("Rejected command from non-owner user id %s", interaction.user.id)
                await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            now = self._now()

            def work() -> tuple[str, int | None]:
                conn = connect(s.db_path)
                try:
                    return commands.cmd_scout(conn, s, opp_id, now=now, llm=self.llm)
                finally:
                    conn.close()

            try:
                text, action_id = await asyncio.to_thread(work)
            except Exception as e:  # noqa: BLE001
                log.error("scout command failed: %s", type(e).__name__)
                text, action_id = "Something went wrong; check the console.", None
            if await self._is_minimal():  # the card holds text from a web page: counts and the app only
                await out.followup(self.settings, interaction,
                                   "Link check handled. Open the desktop app to see it.", ephemeral=True)
                return
            view = action_view(action_id)
            if view is None:
                await out.followup(self.settings, interaction, fit_message(text), ephemeral=True)
            else:
                await out.followup(self.settings, interaction, fit_message(text), view=view, ephemeral=True)

        @self.tree.command(name="plan", description="Plan study blocks around your classes (nothing is exported yet)")
        @app_commands.describe(days="Days ahead to plan (default 7, max 30)",
                               timetable="Optional .ics class timetable; it is saved for next time")
        @deco
        async def plan(interaction: discord.Interaction, days: int = 7,
                       timetable: discord.Attachment | None = None):
            if timetable is None:
                await run(interaction, lambda c, now: commands.cmd_plan(c, s, now=now, days=days), mail="read")
                return
            if not commands.is_owner(interaction.user.id, s):
                await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            ics_bytes = await timetable.read() if timetable.size <= 512 * 1024 else b""
            now = self._now()

            def work_plan() -> str:
                conn = connect(s.db_path)
                try:
                    return commands.cmd_plan(conn, s, now=now, days=days, timetable_ics=ics_bytes)
                finally:
                    conn.close()

            text = fit_message(await asyncio.to_thread(work_plan))
            if await self._is_minimal():
                text = "Plan updated. Open the desktop app to see it."
            await out.followup(self.settings, interaction, text, ephemeral=True)

        @self.tree.command(name="planexport", description="Approve a study plan and get it as an .ics file")
        @app_commands.describe(plan="The plan number /plan showed")
        @deco
        async def planexport(interaction: discord.Interaction, plan: int):
            if not commands.is_owner(interaction.user.id, s):
                await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            now = self._now()

            def work() -> tuple[str, str | None, bytes | None]:
                conn = connect(s.db_path)
                try:
                    return commands.cmd_plan_export(conn, s, plan, now=now)
                finally:
                    conn.close()

            text, filename, data = await asyncio.to_thread(work)
            if await self._is_minimal():  # the file lists item titles: export it from the desktop app instead
                text, data = "Open the desktop app to get the file.", None
            if data is not None:
                await out.followup(self.settings, interaction, 
                    fit_message(text), file=discord.File(io.BytesIO(data), filename=filename), ephemeral=True)
            else:
                await out.followup(self.settings, interaction, fit_message(text), ephemeral=True)

        @self.tree.command(name="timetable", description="Save your class timetable (.ics) for study planning")
        @app_commands.describe(file="Your timetable as an .ics file (512 KB max)")
        @deco
        async def timetable_cmd(interaction: discord.Interaction, file: discord.Attachment):
            if not commands.is_owner(interaction.user.id, s):
                await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            data = await file.read() if file.size <= 512 * 1024 else b"x" * (512 * 1024 + 1)
            now = self._now()

            def work() -> str:
                from secretary.pipeline import study_flow
                conn = connect(s.db_path)
                try:
                    return study_flow.save_timetable_upload(conn, s, data, now=now)
                except ValueError as exc:
                    return f"Not saved: {exc}."
                finally:
                    conn.close()

            await out.followup(self.settings, interaction, fit_message(await asyncio.to_thread(work)), ephemeral=True)

        @self.tree.command(name="studydone", description="Tick off a study block (done or skipped)")
        @app_commands.describe(block="Block number from the digest or /plan", skip="Skipped instead of done")
        @deco
        async def studydone(interaction: discord.Interaction, block: int, skip: bool = False):
            await run(interaction, lambda c, now: commands.cmd_study_block(c, block, now=now, skip=skip), mail="act")

        @self.tree.command(name="effort", description="Set how many hours of study an item needs")
        @app_commands.describe(item="Item number", hours="Hours (0.5-60); leave empty to use the estimate")
        @deco
        async def effort(interaction: discord.Interaction, item: int, hours: float | None = None):
            await run(interaction, lambda c, now: commands.cmd_effort(c, item, hours, now=now), mail="act")

        @self.tree.command(name="studyprefs", description="View or change when the study planner may use your time")
        @app_commands.describe(window="Study hours, e.g. 09:00-22:00", days="mon-fri, daily, mon,wed,fri ...",
                               max_hours="Most study hours a day", prefer="morning, afternoon or evening")
        @deco
        async def studyprefs(interaction: discord.Interaction, window: str | None = None, days: str | None = None,
                             max_hours: float | None = None, prefer: str | None = None):
            await run(interaction, lambda c, now: commands.cmd_studyprefs(
                c, now=now, window=window, days=days, max_hours=max_hours, prefer=prefer))

        @self.tree.command(name="profile", description="View or update student profile")
        @app_commands.describe(update="Update fields as key=value, key2=value2")
        @deco
        async def profile(interaction: discord.Interaction, update: str | None = None):
            await run(interaction, lambda c, now: commands.cmd_profile(c, update, now=now))

        @self.tree.command(name="portfolio", description="Show student opportunity portfolio")
        @deco
        async def portfolio(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_portfolio(c), mail="read")

        @self.tree.command(name="routine", description="View or change when the daily digest runs")
        @app_commands.describe(time="Digest time, e.g. 07:30", days="mon-fri, daily, mon,wed,fri ...",
                               window="Days ahead to show (1-60)",
                               opps_days="Days the digest lists opportunities, e.g. mon,thu or none")
        @deco
        async def routine(interaction: discord.Interaction, time: str | None = None, days: str | None = None,
                          window: int | None = None, opps_days: str | None = None):
            await run(interaction, lambda c, now: commands.cmd_routine(
                c, s, now=now, time=time, days=days, window=window, opps_days=opps_days))

        @self.tree.command(name="sites", description="The sites the bot reads; turn one off or on")
        @app_commands.describe(action="on or off (leave empty to list)", name="The site name, e.g. Canvas")
        @app_commands.choices(action=[app_commands.Choice(name="on", value="on"),
                                      app_commands.Choice(name="off", value="off")])
        @deco
        async def sites(interaction: discord.Interaction, action: str | None = None, name: str | None = None):
            await run(interaction, lambda c, now: commands.cmd_sites(c, s, now=now, action=action, name=name))

        @self.tree.command(name="interests", description="Choose which promos and opportunities to keep or skip")
        @app_commands.describe(keep="Words to always keep, comma-separated (e.g. hackathon, AI, exchange)",
                               skip="Words to always skip, comma-separated (e.g. sports, alumni)",
                               remove="Words to take off both lists")
        @deco
        async def interests(interaction: discord.Interaction, keep: str | None = None,
                            skip: str | None = None, remove: str | None = None):
            await run(interaction, lambda c, now: commands.cmd_interests(
                c, now=now, keep=keep, skip=skip, remove=remove, use_model=s.llm_triage))

        @self.tree.command(name="interested", description="Track an opportunity and add it to your portfolio")
        @app_commands.describe(opp_id="The opportunity # from /opps")
        @deco
        async def interested(interaction: discord.Interaction, opp_id: int):
            await run(interaction, lambda c, now: commands.cmd_interested(c, opp_id, now=now), mail="act")

        @self.tree.command(name="skipped", description="Mail the promo filter skipped (last 3 days)")
        @deco
        async def skipped(interaction: discord.Interaction):
            await run(interaction, lambda c, now: commands.cmd_skipped(c, s, now=now), mail="read")

        @self.tree.command(name="snooze", description="No urgent reminder for an item until later")
        @app_commands.describe(item_id="The item # from an alert or /today", hours="How long (default 24, max 336)")
        @deco
        async def snooze(interaction: discord.Interaction, item_id: int, hours: int = 24):
            await run(interaction, lambda c, now: commands.cmd_snooze(c, item_id, now=now, tz=s.tz, hours=hours), mail="act")

        @self.tree.command(name="draft", description="Draft a question email about an item (never sent)")
        @app_commands.describe(item_id="The item # from an alert or /today")
        @deco
        async def draft(interaction: discord.Interaction, item_id: int):
            await run(interaction, lambda c, now: commands.cmd_draft(c, item_id, now=now, tz=s.tz), mail="read")

        @self.tree.command(name="search", description="Full-text search stored items (SQLite FTS5)")
        @app_commands.describe(query="Keywords or course code to search")
        @deco
        async def search(interaction: discord.Interaction, query: str):
            await run(interaction, lambda c, now: commands.cmd_search(c, query, tz=s.tz), mail="read")

        @self.tree.command(name="audit", description="Show verbatim quote, graph trace, and hash-chain status")
        @app_commands.describe(item_id="The item # to audit")
        @deco
        async def audit(interaction: discord.Interaction, item_id: int):
            await run(interaction, lambda c, now: commands.cmd_audit(c, item_id, tz=s.tz), mail="read")

        @self.tree.command(name="export", description="Export 14-day deadlines + study blocks as an .ics file")
        @app_commands.describe(days="Days ahead to export (default 14)")
        @deco
        async def export(interaction: discord.Interaction, days: int = 14):
            if not commands.is_owner(interaction.user.id, s):
                await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            now = self._now()

            def work() -> tuple[str, str | None, bytes | None]:
                conn = connect(s.db_path)
                try:
                    return commands.cmd_export(conn, s, now=now, days=days)
                finally:
                    conn.close()

            text, filename, data = await asyncio.to_thread(work)
            if await self._is_minimal():
                text, data = "Open the desktop app to get the file.", None
            if data is not None:
                await out.followup(self.settings, interaction, 
                    text, file=discord.File(io.BytesIO(data), filename=filename), ephemeral=True
                )
            else:
                await out.followup(self.settings, interaction, text, ephemeral=True)

    # ---- plain-words chat -------------------------------------------------
    def _mention_text(self, message) -> str | None:
        """The message text without the bot @mention, or None for a server message not aimed at the bot."""
        bot_id = self.user.id if self.user is not None else None
        text = message.content or ""
        if message.guild is None:
            return text
        if bot_id is None or not any(getattr(m, "id", None) == bot_id for m in message.mentions):
            return None
        return text.replace(f"<@{bot_id}>", " ").replace(f"<@!{bot_id}>", " ")

    async def on_message(self, message) -> None:
        if message.author.bot or (self.user is not None and message.author.id == self.user.id):
            return
        text = self._mention_text(message)
        if text is None:
            return
        if not commands.is_owner(message.author.id, self.settings):
            await self._unknown_sender(message)
            return
        await asyncio.to_thread(pairing.PairingStore.for_settings(self.settings).touch, message.author.id)
        if any(_is_pdf_attachment(a) for a in getattr(message, "attachments", None) or ()):
            # A form can hold an HKID and Discord is a cloud service: never read or download it.
            target = message.channel if message.guild is None else message.author
            await out.send(self.settings, target, say("form", "en"), fixed=True, allowed_mentions=NO_MENTIONS)
            return
        text = " ".join(text.split())[:MAX_INPUT_CHARS]
        if not text:
            return
        # before the rate limit and the model: a stop must work while a task runs. With nothing running, "stop"
        # is an ordinary message (it answers a task that waits for the owner).
        if is_stop_word(text) and self.natural.stop_running():
            await out.send(self.settings, message.channel if message.guild is None else message.author,
                           say("stopping", "zh-HK" if any("一" <= c <= "鿿" for c in text) else "en"), fixed=True)
            return
        if not self._rate.allow():
            if not self._rate_notified:
                self._rate_notified = True
                await out.send(self.settings, message.channel,
                                   say("slow", "zh-HK" if any("一" <= c <= "鿿" for c in text) else "en"), fixed=True)
            return
        self._rate_notified = False
        self._last_owner_message = time.monotonic()
        await asyncio.to_thread(on_demand.wake_for_chat, self.settings)
        # a server message is answered in the owner's DMs: private data must not land in a channel
        target = message.channel if message.guild is None else message.author
        try:
            async with message.channel.typing():
                reply = await self.natural.respond(text)
        except Exception as e:  # noqa: BLE001 - type only: messages may hold private text
            log.error("natural-language message failed: %s", type(e).__name__)
            await out.send(self.settings, target, say("error", "en"), fixed=True)
            return
        kwargs: dict = {"allowed_mentions": NO_MENTIONS}
        if reply.view is not None:
            kwargs["view"] = reply.view
        if reply.file is not None:
            kwargs["file"] = discord.File(io.BytesIO(reply.file[0]), filename=reply.file[1])
        sent = await out.send(self.settings, target, reply.text, **kwargs)
        if reply.view is not None and hasattr(reply.view, "message"):
            reply.view.message = sent
        if message.guild is not None:
            await out.send(self.settings, message.channel, say("guild", "en"), fixed=True)

    async def _unknown_sender(self, message) -> None:
        """A stranger: a pairing code, one decline, or nothing. Never data, never the model.
        A server message from a stranger is always ignored, so codes never land in a channel."""
        uid = message.author.id
        store = pairing.PairingStore.for_settings(self.settings)
        decision = await asyncio.to_thread(pairing.decide, self.settings, uid,
                                           is_dm=message.guild is None, store=store)
        if decision == "pair":
            name = str(getattr(message.author, "name", "") or "")
            code = await asyncio.to_thread(store.request_code, uid, name)
            if code is not None:
                log.info("Pairing code issued for user id %s (approve it on this PC)", uid)
                await out.send(self.settings, message.channel, say("pair", "en").format(code=code),
                               fixed=True, allowed_mentions=NO_MENTIONS)
                return
        elif decision == "decline":
            if await asyncio.to_thread(store.should_decline, uid):
                await out.send(self.settings, message.channel, say("decline", "en"), fixed=True,
                               allowed_mentions=NO_MENTIONS)
                return
        log.warning("Ignored message from non-owner user id %s", uid)

    # ---- scheduled work -------------------------------------------------
    async def _watch_tick(self) -> None:
        """Run due watches (read only) and DM the owner what changed. Paused: nothing runs."""
        from secretary import watch as watch_mod

        if commands.owner_id(self.settings) == 0:
            return
        now = self._now()

        def work() -> list:
            conn = connect(self.settings.db_path)
            try:
                if repo.is_paused(conn):
                    return []
                return watch_mod.run_due(conn, self.chat.watch_read, now=now)
            finally:
                conn.close()

        changed = await asyncio.to_thread(work)
        minimal = await self._is_minimal() if changed else False
        for w, text, first in changed:
            if minimal:  # counts only: the page's text stays on the PC
                await self._dm_owner(f"Watch #{w.id} on {w.site_name} has news. Ask \"what are you watching\" in "
                                     "the dashboard to see it.")
            else:
                await self._dm_owner(watch_mod.message(w, text, first=first))

    async def _dm_owner(self, text: str, view: discord.ui.View | None = None, *,
                        allowed_mentions: discord.AllowedMentions | None = None) -> None:
        user = await self.fetch_user(commands.owner_id(self.settings))
        payload = fit_message(text)
        kw: dict = {}
        if view is not None:
            kw["view"] = view
        if allowed_mentions is not None:
            kw["allowed_mentions"] = allowed_mentions
        for attempt in range(3):
            try:
                await out.send(self.settings, user, payload, **kw)
                return
            except discord.HTTPException as exc:
                if getattr(exc, "status", None) != 429 or attempt >= 2:
                    raise
                wait_s = min(float(getattr(exc, "retry_after", 0.5) or 0.5), 10.0) * (attempt + 1)
                await self._sleep(wait_s)

    async def handle_fix_date_modal(
        self, interaction: discord.Interaction, item_id: int, date_str: str, time_str: str
    ) -> None:
        if not commands.is_owner(interaction.user.id, self.settings):
            await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        now = self._now()

        def work() -> str:
            conn = connect(self.settings.db_path)
            try:
                requestlog.log(conn, "button", "", "fix", now=now)
                return commands.cmd_fix_date(
                    conn, item_id, date_str=date_str, time_str=time_str, now=now, tz=self.settings.tz
                )
            finally:
                conn.close()

        text = await asyncio.to_thread(work)
        if await self._is_minimal():
            text = "Request handled. Open the desktop app to see the details."
        await out.followup(self.settings, interaction, fit_message(text), ephemeral=True)

    async def handle_item_button(self, interaction: discord.Interaction, act: str, item_id: int) -> None:
        """Done / Calendar / Snooze / Not relevant / Fix Date / Mark Optional taps. Owner-only."""
        if not commands.is_owner(interaction.user.id, self.settings):
            log.warning("Rejected button from non-owner user id %s", interaction.user.id)
            await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
            return
        if act == "fix":
            await interaction.response.send_modal(FixDateModal(item_id))
            return
        await interaction.response.defer(ephemeral=True)
        now = self._now()

        def work() -> tuple[str, str | None, bytes | None]:
            conn = connect(self.settings.db_path)
            try:
                requestlog.log(conn, "button", "", act, now=now)
                if act == "cal":
                    return commands.cmd_add_to_calendar(conn, item_id, now=now)
                if act == "zz":
                    return commands.cmd_snooze(conn, item_id, now=now, tz=self.settings.tz), None, None
                if act in ("mok", "mno"):
                    return commands.cmd_answer_held(conn, item_id, fine=act == "mok", now=now), None, None
                if act == "opt":
                    return commands.cmd_mark_optional(conn, item_id, now=now), None, None
                fn = commands.cmd_done if act == "done" else commands.cmd_not_relevant
                return fn(conn, item_id, now=now), None, None
            finally:
                conn.close()

        try:
            text, filename, data = await asyncio.to_thread(work)
        except Exception as e:  # noqa: BLE001 - type only: messages may hold private text
            log.error("button %s failed: %s", act, type(e).__name__)
            text, filename, data = "Something went wrong; check the console.", None, None
        else:
            if await self._is_minimal():
                text, data = "Request handled. Open the desktop app to see the details.", None
        if data is not None:
            await out.followup(self.settings, interaction, text, file=discord.File(io.BytesIO(data), filename=filename),
                                            ephemeral=True)
        else:
            await out.followup(self.settings, interaction, text, ephemeral=True)

    async def handle_action_button(self, interaction: discord.Interaction, act: str, action_id: int) -> None:
        """Approve / Reject taps on pending T2 actions (e.g. scout_url). Owner-only."""
        if not commands.is_owner(interaction.user.id, self.settings):
            log.warning("Rejected action button from non-owner user id %s", interaction.user.id)
            await out.reply(self.settings, interaction, NOT_AUTHORISED, fixed=True, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        now = self._now()

        def work() -> str:
            conn = connect(self.settings.db_path)
            try:
                return commands.cmd_handle_action(
                    conn, self.settings, act, action_id, now=now, llm=self.llm
                )
            finally:
                conn.close()

        try:
            text = fit_message(await asyncio.to_thread(work))
        except Exception as e:  # noqa: BLE001
            log.error("action button %s failed: %s", act, type(e).__name__)
            text = "Something went wrong; check the console."
        else:
            if await self._is_minimal():
                text = "Request handled. Open the desktop app to see the details."
        await out.followup(self.settings, interaction, text, ephemeral=True)

    def _owner_chatting(self) -> bool:
        last = getattr(self, "_last_owner_message", None)
        return last is not None and time.monotonic() - last < ALERT_QUIET_MIN * 60

    async def _collect_tick(self) -> None:
        async with self._reading:
            await self._collect()

    def _ai_down(self) -> bool:
        """True when this app loads the AI on demand and it is not loaded now. Blocking: call it in a thread."""
        return on_demand.available(self.settings) and not server_status(self.settings.llm_base_url).get("up")

    async def _collect(self) -> None:
        now = self._now()
        kw = {"defer_ai": True} if await asyncio.to_thread(self._ai_down) else {}  # new mail waits for the next read
        stats = await asyncio.to_thread(collect_all, self.settings, self.llm, now=now, live=True, **kw) or {}
        await self._send_alerts(stats, now)

    def _read_slot(self, now: dt.datetime) -> tuple[str | None, bool]:
        """(the reading time that is due and not done yet, whether the AI should stay loaded for today's digest)."""
        conn = connect(self.settings.db_path)
        try:
            routine = commands.prefs.load_routine(conn, self.settings)
            done, sent = repo.get_setting(conn, "last_ai_read"), repo.get_setting(conn, "last_digest")
            if repo.is_paused(conn):
                return None, False
        finally:
            conn.close()
        tz = self.settings.tz
        local = now.astimezone(tz)
        digest = dt.datetime.combine(local.date(), routine.digest_time, tzinfo=tz)
        slots = [dt.datetime.combine(local.date(), self.settings.ai_evening_read, tzinfo=tz)]
        slots += [digest + dt.timedelta(days=d) - READ_LEAD for d in (0, 1)]
        slots += [s - dt.timedelta(days=1) for s in slots]
        latest = max(s for s in slots if s <= local).isoformat()
        hold = (local.weekday() in routine.digest_days and sent != local.date().isoformat()
                and digest - READ_LEAD <= local < digest + commands.DIGEST_GRACE)
        return (None if done == latest else latest), hold

    def _waiting(self) -> int:
        conn = connect(self.settings.db_path)
        try:
            return repo.count_pending_raw_items(conn)
        finally:
            conn.close()

    def _slot_done(self, slot: str) -> None:
        conn = connect(self.settings.db_path)
        try:
            repo.set_setting(conn, "last_ai_read", slot)
        finally:
            conn.close()

    def _sync_live_settings(self) -> int:
        from secretary import settings_edit

        conn = connect(self.settings.db_path)
        try:
            settings_edit.apply_overrides(self.settings, conn)
        finally:
            conn.close()
        return int(self.settings.collect_interval_min)

    async def _refresh_live_settings(self) -> None:
        interval = await asyncio.to_thread(self._sync_live_settings)
        if self.collect_loop.minutes != interval:
            self.collect_loop.change_interval(minutes=interval)

    async def _read_tick(self) -> None:
        """Every minute: unload an idle AI; read waiting messages if it is loaded anyway; load it at a reading time."""
        s = self.settings
        await self._guarded("live settings", self._refresh_live_settings)
        await asyncio.to_thread(vision.rest, s)
        if not await asyncio.to_thread(on_demand.available, s) or self._reading.locked():
            return
        if await asyncio.to_thread(on_demand.turned_off, s):
            return  # the owner turned the AI off: new mail waits until it is on again
        now = self._now()
        slot, hold = await asyncio.to_thread(self._read_slot, now)
        await asyncio.to_thread(on_demand.tick, s, hold=hold)
        async with self._reading:
            if not await asyncio.to_thread(self._ai_down):
                waiting = await asyncio.to_thread(self._waiting)
                if waiting and waiting != self._left_unread:
                    await self._read(now)
                    if slot:
                        await asyncio.to_thread(self._slot_done, slot)
                return
            wake_now = bool(s.ai_read_on_collect)
            waiting = await asyncio.to_thread(self._waiting) if (slot is None and wake_now) else 0
            if (slot is None and not (wake_now and waiting and waiting != self._left_unread)) \
                    or time.monotonic() - self._started < SETTLE_S or (self._read_after or now) > now:
                return
            if await asyncio.to_thread(on_demand.running_here, s):
                return  # already loading (someone opened the app): the next tick reads
            await self._collect()  # fetch the newest mail first, still without the AI
            if not await asyncio.to_thread(self._waiting):
                if slot:
                    await asyncio.to_thread(self._slot_done, slot)
                return  # nothing to read: the AI is not loaded at all
            self._read_after = now + READ_RETRY
            if await asyncio.to_thread(on_demand.gpu_in_use, quiet=True):
                log.info("reading waits: the graphics card is in use")
                return
            if not await asyncio.to_thread(on_demand.start, s, reason=on_demand.READ) or \
                    not await asyncio.to_thread(on_demand.wait_ready, s):
                log.error("reading waits: the AI did not start")
                await asyncio.to_thread(on_demand.stop, s)
                return
            try:
                await self._read(self._now())
                if slot:
                    await asyncio.to_thread(self._slot_done, slot)
            finally:
                # Loaded only for this: unload now, unless the digest still needs it or someone started to chat.
                _slot, hold = await asyncio.to_thread(self._read_slot, self._now())
                if not hold and (await asyncio.to_thread(on_demand.read_state, s)).get("reason") == on_demand.READ:
                    await asyncio.to_thread(on_demand.stop, s)

    async def _read(self, now: dt.datetime) -> None:
        if hasattr(self.llm, "mark_online"):
            self.llm.mark_online()
        stats = await asyncio.to_thread(read_waiting, self.settings, self.llm, now=now) or {}
        self._left_unread = await asyncio.to_thread(self._waiting)
        await self._send_alerts(stats, now)

    async def _send_alerts(self, stats: dict, now: dt.datetime) -> None:
        if commands.owner_id(self.settings) == 0:
            return

        def build() -> list[tuple[str, str, list[int]]]:
            conn = connect(self.settings.db_path)
            try:
                if repo.is_paused(conn):  # paused: no alerts, mark nothing
                    return []
                tz = self.settings.tz
                show_urgent = commands.prefs.load_proactive_prefs(conn).urgent_enabled
                return ([("login", t, []) for t in commands.login_alert_texts(conn, stats, now=now)]
                        + [("phish", t, ids) for t, ids in commands.mail_warning_alert_texts(conn, now=now, tz=tz)]
                        + [("ask", t, ids) for t, ids in commands.held_question_texts(conn)]
                        + ([("moved", t, ids) for t, ids in commands.moved_alert_text(conn, tz=tz)] if show_urgent else [])
                        + ([("urgent", t, ids) for t, ids in commands.urgent_alert_text(conn, now=now, tz=tz)] if show_urgent else []))
            finally:
                conn.close()

        def mark(kind: str, ids: list[int]) -> None:
            conn = connect(self.settings.db_path)
            try:
                if kind == "moved":
                    repo.mark_move_alerted(conn, ids, now=now)
                elif kind == "phish":  # ids are message ids here, not item ids; the audit row counts the day's DMs
                    for rid in ids:
                        repo.mark_mail_warnings_alerted(conn, rid, now=now)
                        repo.audit(conn, "bot", "mail_warning_dm", {"raw_item_id": rid}, now=now)
                elif kind == "ask":
                    for rid in ids:
                        repo.mark_mail_warnings_alerted(conn, rid, now=now)
                else:
                    repo.mark_alerted(conn, ids, now=now)
            finally:
                conn.close()

        if self._owner_chatting():
            # The owner is in the middle of a DM conversation: alerts wait for the next tick (nothing is marked
            # alerted, so nothing is lost) instead of landing between a question and its answer.
            log.info("alerts held: the owner wrote in the last %s minutes", ALERT_QUIET_MIN)
            return
        minimal = await self._is_minimal()
        for kind, text, ids in await asyncio.to_thread(build):
            if minimal and kind != "login":  # counts only: no title, sender or quote leaves the PC
                text = messages.build_minimal_alert(kind, len(ids))
            # mark alerted only after this message was sent; a phishing DM has no item buttons
            no_buttons = kind == "phish" or (minimal and kind != "login")
            view = None if no_buttons else question_view(ids[0]) if kind == "ask" else item_view(ids, compact=True)
            await self._dm_owner(text, view)
            await asyncio.to_thread(mark, kind, ids)
        await self._guarded("proactive", lambda: self._send_proactive(now))
        await self._guarded("windows reminders", lambda: self._send_windows_reminders(now))

    async def _send_proactive(self, now: dt.datetime) -> None:
        from secretary.pipeline import proactive

        if commands.owner_id(self.settings) == 0:
            return
        if self._owner_chatting():
            log.info("proactive messages held: the owner wrote in the last %s minutes", ALERT_QUIET_MIN)
            return
        minimal = await self._is_minimal()

        def build() -> list[proactive.ProactiveMessage]:
            conn = connect(self.settings.db_path)
            try:
                return proactive.collect_proactive(conn, self.settings, now=now, minimal=minimal)
            finally:
                conn.close()

        def record(msg: proactive.ProactiveMessage) -> None:
            conn = connect(self.settings.db_path)
            try:
                proactive.record_sent(conn, key=msg.key, kind=msg.kind, now=now)
            finally:
                conn.close()

        async with self._proactive_lock:
            for msg in await asyncio.to_thread(build):
                await self._dm_owner(msg.text, allowed_mentions=NO_MENTIONS)
                await asyncio.to_thread(record, msg)
            await self._guarded("lectures_notify", lambda: self._send_lecture_notifications(now))

    async def _send_lecture_notifications(self, now: dt.datetime) -> None:
        from secretary.lectures import notify as lecture_notify

        if commands.owner_id(self.settings) == 0 or self._owner_chatting():
            return

        def has_pending() -> bool:
            conn = connect(self.settings.db_path)
            try:
                return bool(lecture_notify.collect_pending_notifications(conn, self.settings, now=now))
            finally:
                conn.close()

        if not await asyncio.to_thread(has_pending):
            return
        user = await self.fetch_user(commands.owner_id(self.settings))
        await lecture_notify.send_ready_notifications(
            self.settings.db_path, self.settings, user, now=now, allowed_mentions=NO_MENTIONS
        )

    async def _digest_tick(self) -> None:
        now = self._now()
        await self._guarded("live settings", self._refresh_live_settings)
        try:  # network ledger: write the counts every few minutes (the bot's own timer)
            await asyncio.to_thread(egress.flush_if_due, self.settings.db_path)
        except Exception as e:  # noqa: BLE001
            log.error("ledger flush failed: %s", type(e).__name__)
        await self._guarded("windows reminders", lambda: self._send_windows_reminders(now))
        if commands.owner_id(self.settings) == 0:
            return

        def build() -> tuple[str | None, str | None, str | None]:
            conn = connect(self.settings.db_path)
            try:
                if self._reading.locked() and commands.digest_due(  # still reading new mail: a few more minutes
                        commands.prefs.load_routine(conn, self.settings), now=now + dt.timedelta(minutes=5),
                        tz=self.settings.tz, last_sent=repo.get_setting(conn, "last_digest")):
                    return None, None, None
                minimal = detail_level(conn, self.settings) == "minimal"
                llm = None if minimal else self.llm  # a minimal digest has no model-written sentence
                daily = commands.scheduled_digest(conn, self.settings, now=now, llm=llm)
                weekly = commands.scheduled_weekly(conn, self.settings, now=now, llm=llm)
                if minimal:
                    from secretary.pipeline import weekly_review as _wr

                    tz = self.settings.tz
                    daily = messages.build_minimal_digest(conn, now=now, tz=tz) if daily else None
                    weekly = (messages.build_minimal_weekly(
                        conn, now=now, tz=tz, show_grades=_wr.weekly_grades_enabled(conn, self.settings)
                    ) if weekly else None)
                # goes out with the weekly review, so it is also once a week and never while paused
                promo = promo_cleanup.weekly_summary(conn, now=now, minimal=minimal) if weekly else None
                return daily, weekly, promo
            finally:
                conn.close()

        daily, weekly, promo = await asyncio.to_thread(build)
        if daily:
            await self._dm_owner(daily)
            if (await asyncio.to_thread(on_demand.read_state, self.settings)).get("reason") == on_demand.READ \
                    and not self._reading.locked():
                await asyncio.to_thread(on_demand.stop, self.settings)  # it was kept loaded only for this digest
        if weekly:
            await self._dm_owner(weekly)
        if promo:
            await self._dm_owner(promo)
        await self._guarded("proactive", lambda: self._send_proactive(now))
        await self._guarded("event reminders", lambda: self._send_event_reminders(now))
        await self._guarded("life reminders", lambda: self._send_life_reminders(now))

    async def _send_windows_reminders(self, now: dt.datetime) -> None:
        """The same reminders as Windows notifications; they have their own keys, so each place shows one once."""
        def work() -> None:
            from secretary.win_notify import dispatch_windows_reminders

            conn = connect(self.settings.db_path)
            try:
                dispatch_windows_reminders(conn, self.settings, now=now)
            finally:
                conn.close()

        await asyncio.to_thread(work)

    async def _send_life_reminders(self, now: dt.datetime) -> None:
        """Bills, renewals, appointments and things to collect (pipeline/life.py)."""
        from secretary.pipeline import life, proactive

        if self._owner_chatting():
            return
        minimal = await self._is_minimal()

        def build() -> list[life.LifeReminder]:
            conn = connect(self.settings.db_path)
            try:
                return life.collect_life_reminders(conn, self.settings, now=now)
            finally:
                conn.close()

        def record(rem: life.LifeReminder) -> None:
            conn = connect(self.settings.db_path)
            try:
                for key in rem.member_keys:
                    proactive.record_sent(conn, key=key, kind="life", now=now)
            finally:
                conn.close()

        for rem in await asyncio.to_thread(build):
            text = messages.build_minimal_alert("life", len(rem.member_keys)) if minimal else fit_message(rem.text)
            await self._dm_owner(text, allowed_mentions=NO_MENTIONS)
            await asyncio.to_thread(record, rem)

    async def _send_event_reminders(self, now: dt.datetime) -> None:
        from secretary.pipeline import proactive

        minimal = await self._is_minimal()

        def build() -> list[proactive.ProactiveMessage]:
            conn = connect(self.settings.db_path)
            try:
                return proactive.event_reminders(conn, self.settings, now=now, minimal=minimal)
            finally:
                conn.close()

        def record(msg: proactive.ProactiveMessage) -> None:
            conn = connect(self.settings.db_path)
            try:
                proactive.record_sent(conn, key=msg.key, kind=msg.kind, now=now)
            finally:
                conn.close()

        for msg in await asyncio.to_thread(build):
            await self._dm_owner(msg.text, allowed_mentions=NO_MENTIONS)
            await asyncio.to_thread(record, msg)

    async def _index_notes(self) -> None:
        await asyncio.to_thread(sync_notes, self.settings)

    async def _guarded(self, name: str, tick: Callable) -> None:
        try:
            await tick()
        except Exception as e:  # noqa: BLE001 - a failed tick must not kill the loop
            log.error("%s failed: %s", name, type(e).__name__)

    async def setup_hook(self) -> None:
        self.add_dynamic_items(ItemButton, MessageButton, ActionButton)  # buttons on old messages keep working after a restart
        await self.tree.sync()
        if self.settings.notes_dir is not None:  # index the notes folder at start without blocking the loop
            self._notes_task = asyncio.create_task(self._guarded("notes", self._index_notes))
        self.collect_loop.before_loop(self.wait_until_ready)
        self.digest_loop.before_loop(self.wait_until_ready)
        self.collect_loop.start()
        self.digest_loop.start()
        self.watch_loop.start()
        self.read_loop.start()

    async def on_ready(self) -> None:
        log.info("Bot ready as %s", self.user)


def run_bot(settings: Settings, llm: JsonLLM | None = None) -> None:
    if not settings.discord_bot_token:
        raise RuntimeError("DISCORD_BOT_TOKEN is empty: set it in .env before running the bot")
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if commands.owner_id(settings) == 0:
        log.warning("No owner yet: DM the bot from your own Discord account, then approve the pairing code "
                    "on this PC (dashboard Settings, or: secretary pairing approve CODE)")
    llm = llm or make_llm(settings)
    SecretaryBot(settings, llm).run(settings.discord_bot_token, log_handler=None)
