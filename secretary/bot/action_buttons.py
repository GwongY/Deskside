"""Persistent Approve / Reject buttons for pending T2 actions (e.g., scout_url)."""
from __future__ import annotations

import re

import discord


class ActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"act:(?P<act>ok|no):(?P<id>[0-9]{1,12})",
):
    def __init__(self, act: str, action_id: int) -> None:
        label = "Approve" if act == "ok" else "Reject"
        style = discord.ButtonStyle.primary if act == "ok" else discord.ButtonStyle.danger
        emoji = "✅" if act == "ok" else "❌"
        super().__init__(
            discord.ui.Button(
                label=label,
                style=style,
                emoji=emoji,
                custom_id=f"act:{act}:{action_id}",
            )
        )
        self.act = act
        self.action_id = action_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> "ActionButton":
        return cls(match["act"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_action_button(interaction, self.act, self.action_id)


def action_view(action_id: int | None) -> discord.ui.View | None:
    if action_id is None:
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(ActionButton("ok", action_id))
    view.add_item(ActionButton("no", action_id))
    return view
