"""The only place in secretary/bot/ that sends text to Discord (docs/PRIVACY_PROOF_SPEC.md A2).

Every message runs `outbound.check_outbound` first. A hit (a stored personal detail, an HKID / phone / card
shaped string, a planted decoy or a prompt canary) means the message is NOT sent: the owner gets a fixed
sentence instead, and the block is audited (channel and kinds, never the text). `tests/test_outbound_chokepoints.py`
fails if any other file in secretary/bot/ calls `.send(` or `.send_message(`.

`fixed=True` is for literal strings written in code (not authorised, cancelled, ...). They cannot hold data, so
they skip the check.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from secretary.config import Settings
from secretary.safety import outbound

log = logging.getLogger("secretary.bot")


async def guard_text(settings: Settings, text: str, *, fixed: bool = False) -> tuple[str, bool]:
    """(text to send, held_back). The check runs in a worker thread: it opens SQLite and the vault."""
    if fixed or not text:
        return text, False
    try:
        verdict = await asyncio.to_thread(outbound.check_outbound_for, settings, text, channel="discord")
    except Exception as exc:  # noqa: BLE001 - fail closed: an unreadable check means the message is held back
        log.error("outbound check failed: %s", type(exc).__name__)
        return outbound.HELD_BACK_DISCORD, True
    if verdict.ok:
        return text, False
    await asyncio.to_thread(outbound.record_block_for, settings, "discord", verdict, now=datetime.now(timezone.utc))
    log.warning("held back a Discord message (%s)", ",".join(verdict.kinds))
    return outbound.HELD_BACK_DISCORD, True


def _held_kwargs(kw: dict[str, Any]) -> dict[str, Any]:
    """A held-back message goes out alone: no attachment or buttons built from the blocked text."""
    return {k: v for k, v in kw.items() if k not in ("file", "files", "view", "embed", "embeds")}


async def send(settings: Settings, target: Any, text: str, *, fixed: bool = False, **kw: Any) -> Any:
    """`target.send(text)` for a channel, user or DM."""
    out, held = await guard_text(settings, text, fixed=fixed)
    return await target.send(out, **(_held_kwargs(kw) if held else kw))


async def reply(settings: Settings, interaction: Any, text: str, *, fixed: bool = False, **kw: Any) -> Any:
    """`interaction.response.send_message(text)`."""
    out, held = await guard_text(settings, text, fixed=fixed)
    return await interaction.response.send_message(out, **(_held_kwargs(kw) if held else kw))


async def followup(settings: Settings, interaction: Any, text: str, *, fixed: bool = False, **kw: Any) -> Any:
    """`interaction.followup.send(text)`."""
    out, held = await guard_text(settings, text, fixed=fixed)
    return await interaction.followup.send(out, **(_held_kwargs(kw) if held else kw))
