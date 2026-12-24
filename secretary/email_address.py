"""What counts as one plain email address (used by the sender, the chat and the profile)."""
from __future__ import annotations

import re

# A plain address: no display names, quotes, angle brackets, commas or semicolons, so one
# string is always exactly one recipient in Outlook's To/Cc fields.
EMAIL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
_FULL_EMAIL_RE = re.compile(rf"^{EMAIL_RE.pattern}$")


def is_plain_address(addr: str) -> bool:
    return bool(_FULL_EMAIL_RE.match(addr or "")) and ".." not in addr
