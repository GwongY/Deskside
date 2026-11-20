"""Persistent one-tap buttons on alert messages: Done, Add to calendar, Snooze, Not relevant.

The action and item id live in the button's custom_id ("sec:<act>:<id>"), and the bot registers
ItemButton as a dynamic item at start-up, so buttons on old messages keep working after a
restart. The owner check and all work happen in SecretaryBot.handle_item_button.
"""
from __future__ import annotations

import discord

ACTIONS = {
    "done": ("✅ Done", discord.ButtonStyle.success),
    "cal": ("📅 Calendar", discord.ButtonStyle.primary),
    "zz": ("💤 Snooze 1 day", discord.ButtonStyle.secondary),
    "hide": ("🚫 Not relevant", discord.ButtonStyle.secondary),
}
MAX_ITEMS = 5  # Discord allows 5 rows of buttons per message


class ItemButton(discord.ui.DynamicItem[discord.ui.Button], template=r"sec:(?P<act>done|cal|zz|hide):(?P<id>[0-9]{1,12})"):
    def __init__(self, act: str, item_id: int) -> None:
        label, style = ACTIONS[act]
        super().__init__(discord.ui.Button(label=f"{label} #{item_id}", style=style,
                                           custom_id=f"sec:{act}:{item_id}"))
        self.act = act
        self.item_id = item_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match, /):
        return cls(match["act"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_item_button(interaction, self.act, self.item_id)


def item_view(item_ids: list[int], *, calendar: bool = True) -> discord.ui.View | None:
    """One row of buttons per item (first MAX_ITEMS items); None when there is nothing to attach."""
    if not item_ids:
        return None
    view = discord.ui.View(timeout=None)
    for row, item_id in enumerate(item_ids[:MAX_ITEMS]):
        for act in ("done", "cal", "zz", "hide") if calendar else ("done", "zz", "hide"):
            button = ItemButton(act, item_id)
            button.item.row = row
            view.add_item(button)
    return view
