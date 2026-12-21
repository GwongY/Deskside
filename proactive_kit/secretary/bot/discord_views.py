"""Discord interactive button views for one-tap feedback and T2 action approvals.

Every button interaction verifies `is_owner(interaction.user.id, settings)` and audits
unauthorized attempts.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

import discord

from secretary.bot import commands
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect


async def _check_owner(interaction: discord.Interaction, settings: Settings) -> bool:
    if commands.is_owner(interaction.user.id, settings):
        return True
    conn = connect(settings.db_path)
    try:
        repo.audit(
            conn,
            "unknown",
            "unauthorized_button",
            {"user_id": interaction.user.id},
            now=datetime.now(timezone.utc),
        )
    finally:
        conn.close()
    await interaction.response.send_message("Owner-only control.", ephemeral=True)
    return False


class ItemActionView(discord.ui.View):
    """Attach to urgent alerts or item cards for one-tap Done / Not relevant."""

    def __init__(self, item_id: int, settings: Settings, *, timeout: float | None = None):
        super().__init__(timeout=timeout)
        self.item_id = item_id
        self.settings = settings

    @discord.ui.button(label="Done", style=discord.ButtonStyle.success, emoji="✅")
    async def done_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _check_owner(interaction, self.settings):
            return
        conn = connect(self.settings.db_path)
        try:
            reply = commands.cmd_done(conn, self.item_id, now=datetime.now(timezone.utc))
        finally:
            conn.close()
        self.stop()
        await interaction.response.send_message(reply, ephemeral=True)

    @discord.ui.button(label="Not relevant", style=discord.ButtonStyle.secondary, emoji="🚫")
    async def not_relevant_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _check_owner(interaction, self.settings):
            return
        conn = connect(self.settings.db_path)
        try:
            reply = commands.cmd_not_relevant(conn, self.item_id, now=datetime.now(timezone.utc))
        finally:
            conn.close()
        self.stop()
        await interaction.response.send_message(reply, ephemeral=True)


class T2ActionView(discord.ui.View):
    """Human-in-the-loop Approve / Reject / Snooze buttons for T2 actions (.ics / draft)."""

    def __init__(self, action_id: int, settings: Settings, *, timeout: float | None = None):
        super().__init__(timeout=timeout)
        self.action_id = action_id
        self.settings = settings

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.primary, emoji="📅")
    async def approve_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _check_owner(interaction, self.settings):
            return
        conn = connect(self.settings.db_path)
        try:
            res = commands.cmd_approve_action(conn, self.action_id, now=datetime.now(timezone.utc))
        finally:
            conn.close()
        self.stop()
        if not res.get("ok"):
            await interaction.response.send_message(res["message"], ephemeral=True)
            return
        if res.get("kind") == "export_ics":
            file = discord.File(io.BytesIO(res["ics_bytes"]), filename=res["filename"])
            await interaction.response.send_message(res["message"], file=file, ephemeral=True)
            return
        await interaction.response.send_message(
            f"{res['message']}\n```\n{res.get('draft_text', '')[:1800]}\n```",
            ephemeral=True,
        )

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, emoji="❌")
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _check_owner(interaction, self.settings):
            return
        conn = connect(self.settings.db_path)
        try:
            reply = commands.cmd_reject_action(conn, self.action_id, now=datetime.now(timezone.utc))
        finally:
            conn.close()
        self.stop()
        await interaction.response.send_message(reply, ephemeral=True)

    @discord.ui.button(label="Snooze", style=discord.ButtonStyle.secondary, emoji="⏰")
    async def snooze_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _check_owner(interaction, self.settings):
            return
        conn = connect(self.settings.db_path)
        try:
            reply = commands.cmd_snooze_action(conn, self.action_id, now=datetime.now(timezone.utc))
        finally:
            conn.close()
        self.stop()
        await interaction.response.send_message(reply, ephemeral=True)
