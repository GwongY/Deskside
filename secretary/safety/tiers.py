"""Permission tiers T0-T3 implementation."""
from __future__ import annotations

from typing import Literal

Tier = Literal["T0", "T1", "T2", "T3"]


class PermissionTierError(Exception):
    """Raised when an action violates permission tier safety rules."""


def can_execute_tier(tier: Tier | str, *, approved: bool = False) -> tuple[bool, str]:
    """Check if an action in a given tier is allowed to execute.

    - T0: Read & parse. Automatic.
    - T1: Local DB write, send owner notification. Automatic.
    - T2: External action (calendar write, draft email, external web fetch). Needs approval.
    - T3: High-stakes (send email, submit form, payment, delete). Never allowed.
    """
    tier_upper = tier.upper()
    if tier_upper in ("T0", "T1"):
        return True, "auto"

    if tier_upper == "T2":
        if approved:
            return True, "approved"
        return False, "approval required for T2 action"

    if tier_upper == "T3":
        return False, "forbidden: T3 high-stakes actions are not supported by the agent"

    raise ValueError(f"Unknown tier: {tier}")


def assert_tier_allowed(tier: Tier | str, *, approved: bool = False) -> None:
    allowed, reason = can_execute_tier(tier, approved=approved)
    if not allowed:
        raise PermissionTierError(reason)
