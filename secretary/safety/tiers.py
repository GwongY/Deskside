"""Permission tiers T0, T1, T2, T2S and T3."""
from __future__ import annotations

from typing import Literal

Tier = Literal["T0", "T1", "T2", "T2S", "T3"]


class PermissionTierError(Exception):
    """Raised when an action violates permission tier safety rules."""


def can_execute_tier(tier: Tier | str, *, approved: bool = False) -> tuple[bool, str]:
    """Check if an action in a given tier is allowed to execute.

    - T0: Read & parse. Automatic.
    - T1: Local DB write, send owner notification. Automatic.
    - T2: Staged output on this PC (calendar file, text draft, checking a link), or one exact website step. Needs approval.
    - T2S: Send one email through the owner's Outlook. Needs a signed approval of the exact
      message; the extra rules (owner-sourced recipients, daily limit, no suspicious source)
      are enforced in `chat/service.py` and `pipeline/send_mail.py`.
    - Share rule (standing approval, Friends): one owner-set `share` rule for one allowed topic
      with one connected friend (`secretary/friends/rules.py`). It is a standing approval only for
      that topic and friend; `ask` topics create a signed T2 held draft, and `never` is refused.
    - T3: Pay, transfer, make a final submission, log in, drop, delete. Never allowed.
    """
    tier_upper = tier.upper()
    if tier_upper in ("T0", "T1"):
        return True, "auto"

    if tier_upper in ("T2", "T2S"):
        if approved:
            return True, "approved"
        return False, f"approval required for {tier_upper} action"

    if tier_upper == "T3":
        return False, "forbidden: T3 high-stakes actions are not supported by the agent"

    raise ValueError(f"Unknown tier: {tier}")


def assert_tier_allowed(tier: Tier | str, *, approved: bool = False) -> None:
    allowed, reason = can_execute_tier(tier, approved=approved)
    if not allowed:
        raise PermissionTierError(reason)
