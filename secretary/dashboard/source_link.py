"""Where "open the source" goes for one item: the course page it was read from, or the mailbox it arrived in.

The address never comes from the text of a message: a course page must be on the host of one of the owner's own sites,
a mail opens a search for its subject in Gmail, or the owner's own Outlook site. A held (suspicious) item opens nothing.
"""
from __future__ import annotations

import sqlite3
import webbrowser
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from secretary.store import repo

MAX_TEXT = 60_000


@dataclass(frozen=True)
class Target:
    label: str
    url: str


def _host(url: str | None) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def target(conn: sqlite3.Connection, settings: Any, prov: dict[str, Any], external_id: str) -> Target | None:
    if prov["suspicious"]:
        return None
    sites = repo.list_sites(conn)
    if prov["source_group"] == "lms":
        url, host = prov["url"], _host(prov["url"])
        own = {h.lower() for s in sites for h in (_host(s.start_url), *s.allowed_hosts) if h}
        if not url or not url.lower().startswith("https://") or "@" in urlsplit(url).netloc or host not in own:
            return None
        return Target(f"Open on {prov['source_label']}", url)
    if prov["source_group"] != "email":
        return None
    if external_id.startswith("owa_"):
        site = next((s for s in sites if s.kind == "outlook" and s.start_url.lower().startswith("https://")), None)
        return Target("Open Outlook", site.start_url) if site else None
    if external_id.startswith("email_"):
        words = " ".join((prov["subject"] or "").replace('"', " ").split())[:150]
        if words:
            account = quote((getattr(settings, "gmail_address", "") or "").strip())
            return Target("Find it in Gmail", "https://mail.google.com/mail/" + (f"?authuser={account}" if account else "")
                          + "#search/" + quote(f'subject:"{words}"', safe=""))
    return None


def open_in_browser(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except (webbrowser.Error, OSError):
        return False
