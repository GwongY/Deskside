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
    "fix": ("✏️ Fix Date", discord.ButtonStyle.secondary),
    "opt": ("🏷️ Mark Optional", discord.ButtonStyle.secondary),
}
MAX_ITEMS = 5  # Discord allows 5 rows of buttons per message


class FixDateModal(discord.ui.Modal):
    """Owner modal to correct an item's due date/time and log preference feedback."""

    due_date = discord.ui.TextInput(
        label="Due Date (YYYY-MM-DD)",
        placeholder="2026-12-15",
        required=True,
        max_length=10,
    )
    due_time = discord.ui.TextInput(
        label="Due Time (HH:MM, leave blank if untimed)",
        placeholder="23:59",
        required=False,
        max_length=5,
    )

    def __init__(self, item_id: int) -> None:
        super().__init__(title=f"Fix Date for Item #{item_id}")
        self.item_id = item_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_fix_date_modal(
            interaction,
            self.item_id,
            str(self.due_date.value),
            str(self.due_time.value or ""),
        )


class ItemButton(discord.ui.DynamicItem[discord.ui.Button], template=r"sec:(?P<act>done|cal|zz|hide|fix|opt):(?P<id>[0-9]{1,12})"):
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


MESSAGE_ACTIONS = {
    "mok": ("✅ It is fine, show it", discord.ButtonStyle.success),
    "mno": ("🚫 Keep it hidden", discord.ButtonStyle.secondary),
}


class MessageButton(discord.ui.DynamicItem[discord.ui.Button], template=r"sec:(?P<act>mok|mno):(?P<id>[0-9]{1,12})"):
    """The owner's answer about one held message (the id is a message id, not an item id)."""

    def __init__(self, act: str, raw_item_id: int) -> None:
        label, style = MESSAGE_ACTIONS[act]
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"sec:{act}:{raw_item_id}"))
        self.act = act
        self.raw_item_id = raw_item_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match, /):
        return cls(match["act"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_item_button(interaction, self.act, self.raw_item_id)


def question_view(raw_item_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for act in MESSAGE_ACTIONS:
        view.add_item(MessageButton(act, raw_item_id))
    return view


def item_view(item_ids: list[int], *, calendar: bool = True, compact: bool = False) -> discord.ui.View | None:
    """One row of buttons per item (first MAX_ITEMS items); None when there is nothing to attach. Compact: one
    Done button per item in a single row (an alert listing several items stays one short message; snooze and
    hide are in the dashboard or one tap away on a single-item card)."""
    if not item_ids:
        return None
    view = discord.ui.View(timeout=None)
    if compact and len(item_ids) > 1:
        for item_id in item_ids[:MAX_ITEMS]:
            button = ItemButton("done", item_id)
            button.item.row = 0
            view.add_item(button)
        return view
    for row, item_id in enumerate(item_ids[:MAX_ITEMS]):
        for act in ("done", "cal", "zz", "hide") if calendar else ("done", "zz", "hide"):
            button = ItemButton(act, item_id)
            button.item.row = row
            view.add_item(button)
    return view


def deadline_card_view(item_id: int) -> discord.ui.View:
    """Extended single-item action row including Fix Date modal trigger and Mark Optional."""
    view = discord.ui.View(timeout=None)
    for act in ("done", "cal", "fix", "opt", "hide"):
        button = ItemButton(act, item_id)
        button.item.row = 0
        view.add_item(button)
    return view
