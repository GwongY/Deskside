"""Chrome CDP session-expiry detection and rate-limited owner notification helper."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from secretary.store import repo

_LOGIN_URL_MARKERS = (
    "login.microsoftonline.com",
    "adfs.",
    "/webapps/login",
    "/login/canvas",
    "/auth/login",
    "idp.polyu.edu.hk",
)
_LOGIN_TITLE_MARKERS = ("sign in", "log in", "polyu netid", "single sign-on")


def is_login_redirect(url: str, page_title: str = "") -> bool:
    """Return True if a Canvas/Blackboard CDP page landed on a login screen."""
    u = (url or "").casefold()
    t = (page_title or "").casefold()
    return any(m in u for m in _LOGIN_URL_MARKERS) or any(m in t for m in _LOGIN_TITLE_MARKERS)


def should_notify_session_expired(
    conn: sqlite3.Connection,
    source_name: str,
    *,
    now: datetime,
    cooldown_hours: int = 12,
) -> bool:
    """Rate-limit 'please log in again' DMs per source so the owner is not spammed."""
    key = f"session_alert:{source_name.strip().casefold()}"
    last_raw = repo.get_setting(conn, key)
    if last_raw:
        last_dt = datetime.fromisoformat(last_raw)
        if now - last_dt < timedelta(hours=cooldown_hours):
            return False
    repo.set_setting(conn, key, now.isoformat())
    return True
