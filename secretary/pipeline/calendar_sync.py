"""Keep a calendar from Google, Apple or Outlook up to date through its private link. Read only: nothing is ever sent
to the calendar but the request for the file.

The link works like a key (whoever has it can read the calendar), so it is sealed in secrets.json next to the mail
password and never stored in the database, logged, exported, shown again or given to a model.
"""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from secretary import secret_store
from secretary.pipeline import calendar_book, live_scout
from secretary.pipeline.calendar_book import CalendarError
from secretary.safety import egress
from secretary.safety.allowlist import is_blocked_ip
from secretary.store import repo

EVERY = timedelta(minutes=30)
MAX_LINKS = 10
NO_LINK = "Paste this calendar's link again to keep it up to date."
# Where Google, Apple and Microsoft hand out calendar links. Any other address needs the owner to add it on the page.
KNOWN_HOSTS = ("calendar.google.com", "outlook.live.com", "outlook.office365.com", "outlook.office.com", ".icloud.com")
# An address ends at a space, a quote, a bracket or Chinese text ("...basic.ics幫我加"); "https://" may be missing.
LINK_RE = re.compile(r"(?:(?:webcal|https?)://|\b(?=(?:calendar\.google|outlook\.(?:live|office|office365)|p\d+-caldav\.icloud)\.com/))"
                     r"[^\s<>\"'`()\[\]{}\u3000-\u303f\u3400-\u9fff\uff00-\uffef]+", re.I)


def clean_link(link: str) -> str:
    """The https address of a calendar link, or a CalendarError that says what to do."""
    url = (link or "").strip().strip("<>\"'")
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.lower().startswith("https://") or any(c.isspace() for c in url):
        raise CalendarError("Paste the whole calendar link. It starts with https:// or webcal://.")
    parts = urlsplit(url)
    if parts.hostname == "calendar.google.com" and "/ical/" not in parts.path:
        raise CalendarError("That is the page of your Google calendar, not its private link. In Google Calendar open Settings, "
                            "choose the calendar, and copy \"Secret address in iCal format\".")
    if parts.path.lower().endswith(".html"):
        raise CalendarError("That link opens a web page. In Outlook copy the ICS link, not the HTML link.")
    try:
        live_scout.check_url(url)
    except live_scout.BlockedURL as exc:
        raise CalendarError("That address can't be used for a calendar.") from exc
    return url


def is_known(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or (h.startswith(".") and host.endswith(h)) for h in KNOWN_HOSTS)


def find_link(text: str) -> str | None:
    """A calendar link pasted into the chat, or None. Only addresses that can be nothing else."""
    for m in LINK_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;!?")
        url = url if "://" in url else "https://" + url
        try:
            path = urlsplit(url).path.lower()
            known = is_known(url)
        except ValueError:
            continue
        if (url.lower().startswith("webcal://") or path.endswith(".ics") or "/calendar/ical/" in path
                or known and re.search(r"/published/|/calendar/[^/]{16,}", path)):
            return url
    return None


def fetch(url: str, *, resolver: Callable[[str, int], str] | None = None, transport: httpx.BaseTransport | None = None) -> bytes:
    """Download the calendar: https only, public addresses only, 5 MB, 45 seconds."""
    resolver = resolver or live_scout._resolve_public_ip
    give_up_at = time.monotonic() + live_scout.FETCH_TOTAL_S
    home = ".".join((urlsplit(url).hostname or "").split(".")[-2:])
    with httpx.Client(follow_redirects=False, timeout=live_scout.FETCH_TIMEOUT_S, trust_env=False, transport=transport) as client:
        for _ in range(live_scout.MAX_REDIRECTS + 1):
            scheme, host, port = live_scout.check_url(url)
            if scheme != "https" or ".".join(host.split(".")[-2:]) != home:
                raise live_scout.BlockedURL("redirect to another site")
            ip = resolver(host, port)
            if is_blocked_ip(ip):
                raise live_scout.BlockedURL("resolved to non-public IP")
            egress.expect_host(host, minutes=2, ips=(ip,), category=egress.CALENDAR)
            with client.stream("GET", live_scout._ip_pinned_url(url, ip, scheme, port),
                               headers={"Host": host, "User-Agent": "Calendar reader", "Accept": "text/calendar"},
                               extensions={"sni_hostname": host}) as resp:
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    url = urljoin(url, resp.headers["location"])
                    continue
                resp.raise_for_status()
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > calendar_book.MAX_BYTES:
                        raise CalendarError("That calendar is larger than 5 MB.")
                    if time.monotonic() > give_up_at:
                        raise CalendarError("The calendar took too long to answer.")
                return bytes(buf)
    raise live_scout.BlockedURL("too many redirects")


def _why(exc: Exception) -> str:
    """What went wrong, in words the owner can use. Never the address."""
    if isinstance(exc, CalendarError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code in (401, 403, 404, 410):
            return "The link no longer works. Copy a new one from your calendar and connect it again."
        return "The calendar service has a problem right now. I will try again later."
    return "I could not reach the calendar. I will try again later."


def connect(conn: sqlite3.Connection, settings: Any, link: str, *, name: str = "", now: datetime,
            get: Callable[[str], bytes] = fetch) -> dict[str, Any]:
    """Read the calendar behind a link and keep it. Nothing is saved when it cannot be read."""
    if getattr(settings, "offline_mode", False):
        raise CalendarError("Offline mode is on, so I can't read a calendar link. Turn it off in Settings first.")
    url = clean_link(link)
    have = secret_store.calendar_links(settings)
    if url in have.values():
        raise CalendarError("That calendar is already connected.")
    if len(have) >= MAX_LINKS:
        raise CalendarError(f"You can connect up to {MAX_LINKS} calendars. Remove one first.")
    try:
        found, events = calendar_book.parse_ics(get(url), tz=settings.tz)
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise CalendarError(_why(exc)) from None  # the original error can hold the address
    name = " ".join(name.split())[:80] or found or "Connected calendar"
    # after a restore the events are here but the link is not: the same calendar takes its link back
    sid = calendar_book.same_calendar(conn, events, kind="link", skip=set(have))
    if sid is None:
        sid = calendar_book.add_source(conn, name=name, kind="link", now=now)
    counts = calendar_book.save_feed(conn, sid, events, now=now)  # first: a link kept without its events could not be connected again
    secret_store.save_calendar_link(settings, sid, url, now=now)
    repo.audit(conn, "owner", "calendar_connected", {"source_id": sid, "events": counts["events"]}, now=now)
    return {"source_id": sid, "name": name, **counts}


def sync(conn: sqlite3.Connection, settings: Any, *, now: datetime, force: bool = False,
         get: Callable[[str], bytes] = fetch) -> int:
    """Read every connected calendar that was not read in the last half hour. Returns how many were read."""
    if getattr(settings, "offline_mode", False):
        return 0
    done = 0
    links = secret_store.calendar_links(settings)
    for s in calendar_book.sources(conn):
        url = links.get(int(s["id"]))
        last = s["last_sync_at"]
        if s["kind"] == "link" and url is None and s["last_error"] != NO_LINK:
            conn.execute("UPDATE calendar_source SET last_error = ? WHERE id = ?", (NO_LINK, s["id"]))
            conn.commit()
        if s["kind"] != "link" or url is None or (not force and last and now - datetime.fromisoformat(last) < EVERY):
            continue
        try:
            calendar_book.save_feed(conn, int(s["id"]), calendar_book.parse_ics(get(url), tz=settings.tz)[1], now=now)
            done += 1
        except Exception as exc:  # noqa: BLE001 - the events read last time stay, and mail and sites are still read
            conn.rollback()
            conn.execute("UPDATE calendar_source SET last_sync_at = ?, last_error = ? WHERE id = ?",
                         (repo.utc_iso(now), _why(exc), s["id"]))
            conn.commit()
            repo.audit(conn, "collector", "calendar_error", {"source_id": s["id"], "error": type(exc).__name__}, now=now)
    return done


def disconnect(conn: sqlite3.Connection, settings: Any, source_id: int, *, now: datetime) -> bool:
    secret_store.delete_calendar_link(settings, source_id)
    return calendar_book.remove_source(conn, source_id, now=now)
