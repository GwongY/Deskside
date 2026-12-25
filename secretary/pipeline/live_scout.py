"""On-demand opportunity scouting (/scout <opp_id>) with SSRF + DNS-rebinding defense."""
from __future__ import annotations

import ipaddress
import re
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel

from secretary.procutil import NO_WINDOW, SCOUT_PARSER, frozen
from secretary.domain import Opportunity
from secretary.llm.client import JsonLLM
from secretary.pipeline.opportunities import score_fit
from secretary.prefs import load_interests
from secretary.safety import egress, outbound
from secretary.safety.allowlist import is_allowed_url, is_blocked_ip, normalize_url
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_injection, wrap_untrusted
from secretary.store import repo

MAX_REDIRECTS = 3
MB = 1024 * 1024
MAX_PAGE_BYTES = 5 * MB  # web page or plain text
MAX_PDF_BYTES = 20 * MB  # the same limit as a course file download
MAX_TEXT_CHARS = 8000
FETCH_TIMEOUT_S = 10.0  # for one read
FETCH_TOTAL_S = 45.0  # for the whole file, so a slow site cannot hold the task
PARSER_TIMEOUT_S = 15.0
ALLOWED_PORTS = {None, 80, 443}
ALLOWED_CONTENT_TYPES = frozenset({"text/html", "application/pdf", "text/plain"})
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


class BlockedURL(ValueError):
    """Raised when a URL fails scheme, credential, port, host, or public-IP checks."""


class PageUnreadable(ValueError):
    """The page was reached but cannot be used. The message is fixed text the owner may see."""


class OutboundBlocked(ValueError):
    """The outbound guard held the link back: it holds a personal detail, a decoy or a canary."""


class ScoutResult(BaseModel):
    organiser: str | None = None
    deadline: str | None = None
    eligibility: list[str] = []
    deliverables: list[str] = []
    prizes: list[str] = []
    missing_info: list[str] = []


SCOUT_SYSTEM_PROMPT = (
    "You extract structured facts from one public opportunity web page for a university student.\n"
    "Return concise strings (at most 120 chars each, at most 8 items per list). Never invent facts.\n"
    "deadline: YYYY-MM-DD or YYYY-MM-DDTHH:MM in local time ONLY if stated on the page, else null.\n"
    "missing_info: list key details missing from the page (e.g. team size, exact deadline).\n"
) + UNTRUSTED_RULES


def _is_forbidden_ip(ip_str: str) -> bool:
    return is_blocked_ip(ip_str)


def check_url(url: str) -> tuple[str, str, int]:
    """Validate URL without touching the network. Returns (scheme, hostname, port)."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise BlockedURL("only http and https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise BlockedURL("credentials in URL are not allowed")
    if not parsed.hostname:
        raise BlockedURL("missing hostname")
    try:
        port = parsed.port
    except ValueError as e:
        raise BlockedURL("invalid port") from e
    if port not in ALLOWED_PORTS:
        raise BlockedURL("only ports 80 and 443 are allowed")
    host = parsed.hostname.lower().rstrip(".")
    if not host or "%" in host:
        raise BlockedURL("invalid hostname")
    if host == "localhost" or any(host.endswith(suf) for suf in BLOCKED_SUFFIXES):
        raise BlockedURL("local hostnames are not allowed")
    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is None:
        # Catch non-standard IPv4 forms (decimal, hex, octal, shorthand like 127.1).
        try:
            ip_literal = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            ip_literal = None
    if ip_literal is not None and _is_forbidden_ip(str(ip_literal)):
        raise BlockedURL("private or non-public IP literal")
    effective_port = port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, host, effective_port


def _resolve_public_ip(host: str, port: int) -> str:
    """Resolve host and reject if ANY returned address is non-public (prevents DNS rebinding)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise BlockedURL("hostname did not resolve")
    ips: list[str] = []
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if _is_forbidden_ip(ip_str):
            raise BlockedURL("resolved to non-public IP")
        if ip_str not in ips:
            ips.append(ip_str)
    return ips[0]


def _ip_pinned_url(url: str, ip_str: str, scheme: str, port: int) -> str:
    parsed = urlparse(url)
    host_part = f"[{ip_str}]" if ":" in ip_str else ip_str
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host_part if default_port else f"{host_part}:{port}"
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


class _HTMLTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            s = data.strip()
            if s:
                self.chunks.append(s)


def html_to_text(raw: str, *, max_chars: int = MAX_TEXT_CHARS) -> str:
    p = _HTMLTextParser()
    p.feed(raw or "")
    text = re.sub(r"\s+", " ", " ".join(p.chunks)).strip()
    return text[:max_chars]


def max_bytes_for(ctype: str) -> int:
    return MAX_PDF_BYTES if ctype == "application/pdf" else MAX_PAGE_BYTES


def _too_big(ctype: str) -> PageUnreadable:
    what = "PDF" if ctype == "application/pdf" else "page"
    return PageUnreadable(f"the {what} is bigger than {max_bytes_for(ctype) // MB} MB, so I did not read it. "
                          "Please open the link yourself.")


def parse_untrusted_content_isolated(
    raw_bytes: bytes,
    content_type: str,
    *,
    timeout_s: float = PARSER_TIMEOUT_S,
    max_chars: int = MAX_TEXT_CHARS,
) -> str:
    """Parse HTML/PDF/plain bytes in a bounded-timeout subprocess so malformed payloads cannot hang or crash the bot."""
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype not in ALLOWED_CONTENT_TYPES:
        raise ValueError(f"unsupported content-type: {ctype or 'unknown'}")
    if len(raw_bytes) > max_bytes_for(ctype):  # never a cut file: half a PDF reads as an empty one
        raise _too_big(ctype)
    try:
        proc = subprocess.run(
            [sys.executable, *([SCOUT_PARSER] if frozen() else ["-m", "secretary.pipeline._scout_parser"]), ctype,
             str(max_chars)],
            input=raw_bytes,
            capture_output=True,
            timeout=timeout_s,
            check=True,
            **NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("untrusted content parser timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("untrusted content parser failed") from exc
    return proc.stdout.decode("utf-8", errors="replace")[:max_chars]


def fetch_page(
    url: str,
    *,
    resolver: Callable[[str, int], str] = _resolve_public_ip,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Fetch a public HTML/text page safely: manual redirects, IP pinning + SNI, size and time limits.

    A file over the limit is refused (PageUnreadable), never cut. The text may be one character longer than
    MAX_TEXT_CHARS, which tells run_scout that there was more.

    A redirect may only go to the same host or to an allowlisted site: approval (or the allowlist)
    covers the link the owner saw, not wherever it bounces to.
    """
    current = url
    give_up_at = time.monotonic() + FETCH_TOTAL_S
    first_host = check_url(url)[1]
    with httpx.Client(
        follow_redirects=False,
        timeout=FETCH_TIMEOUT_S,
        trust_env=False,
        transport=transport,
    ) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            scheme, host, port = check_url(current)
            if host != first_host and not is_allowed_url(current):
                raise BlockedURL("redirect to another site that was not approved")
            ip_str = resolver(host, port)
            if is_blocked_ip(ip_str):
                raise BlockedURL("resolved to non-public IP")
            egress.expect_host(host, minutes=2, ips=(ip_str,))  # the owner approved this host: the ledger calls it `scout`
            pinned = _ip_pinned_url(current, ip_str, scheme, port)
            default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
            host_header = host if default_port else f"{host}:{port}"
            extensions = {"sni_hostname": host} if scheme == "https" else {}

            with client.stream(
                "GET",
                pinned,
                headers={"Host": host_header, "User-Agent": "CampusSecretaryScout/1.0"},
                extensions=extensions,
            ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        raise ValueError("redirect without Location header")
                    if _hop >= MAX_REDIRECTS:
                        raise ValueError("too many redirects")
                    current = urljoin(current, loc)
                    continue

                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                if ctype not in ALLOWED_CONTENT_TYPES:
                    raise ValueError(f"unsupported content-type: {ctype or 'unknown'}")

                limit = max_bytes_for(ctype)
                declared = resp.headers.get("content-length") or ""
                if declared.isdecimal() and int(declared) > limit:
                    raise _too_big(ctype)
                buf = bytearray()
                for chunk in resp.iter_bytes():  # counts unpacked bytes, so a small zipped page cannot grow past it
                    if len(buf) + len(chunk) > limit:
                        raise _too_big(ctype)
                    if time.monotonic() > give_up_at:
                        raise PageUnreadable("the site was too slow, so I stopped waiting. Please try again later.")
                    buf.extend(chunk)
                return parse_untrusted_content_isolated(bytes(buf), ctype, max_chars=MAX_TEXT_CHARS + 1)
    raise ValueError("too many redirects")


def _clean_list(items: list[str]) -> list[str]:
    out: list[str] = []
    for x in items:
        s = re.sub(r"\s+", " ", str(x)).strip()[:120]
        if s and s not in out:
            out.append(s)
        if len(out) >= 8:
            break
    return out


def date_on_page(d: date, page_text: str) -> bool:
    """True when the page writes this date in a common form: 2026-12-15, 15 Dec / 15th December,
    December 15, 15/12/2026, 15.12.2026 or 12月15日."""
    text = page_text.casefold()
    day, mon = d.day, d.strftime("%b").casefold()  # "dec"; "december" starts with it
    patterns = [
        re.escape(d.isoformat()),
        rf"\b0?{day}(?:st|nd|rd|th)?\s+{mon}[a-z]*\b",
        rf"\b{mon}[a-z]*\.?\s+0?{day}(?:st|nd|rd|th)?\b",
        rf"\b0?{day}[/.]0?{d.month}[/.](?:{d.year}|{d.year % 100:02d})\b",
        rf"{d.month}\s*月\s*{day}\s*日",
    ]
    return any(re.search(p, text) for p in patterns)


def _parse_verified_deadline(raw: str | None, *, page_text: str, tz: ZoneInfo) -> tuple[datetime | None, bool]:
    """Accept the model's YYYY-MM-DD[THH:MM] only if that date is written on the page."""
    if not raw:
        return None, False
    val = raw.strip()
    if _ISO_DATETIME.fullmatch(val):
        dt = datetime.fromisoformat(val).replace(tzinfo=tz)
        return (dt, True) if date_on_page(dt.date(), page_text) else (None, False)
    if _ISO_DATE.fullmatch(val):
        d = date.fromisoformat(val)
        if not date_on_page(d, page_text):
            return None, False
        return datetime(d.year, d.month, d.day, tzinfo=tz), False
    return None, False


def _rescore_fit(conn: sqlite3.Connection, opp: Opportunity, page_text: str) -> tuple[float, str]:
    """Fit against the page text, with the same scoring as mail-based cards."""
    return score_fit(f"{opp.name}\n{page_text}", profile=repo.get_profile(conn),
                     interests=load_interests(conn))


def run_scout(
    conn: sqlite3.Connection,
    llm: JsonLLM,
    opp_id: int,
    *,
    now: datetime,
    tz: ZoneInfo,
    fetcher: Callable[[str], str] = fetch_page,
    settings=None,
) -> Opportunity:
    """Fetch, extract, clash-check, and persist scouted opportunity details."""
    opp = repo.get_opportunity(conn, opp_id)
    if not opp:
        raise LookupError(f"No opportunity #{opp_id}")
    if not opp.official_url:
        raise ValueError("Opportunity has no URL")
    if settings is not None and getattr(settings, "offline_mode", False):
        raise PermissionError("Offline mode is on: the scout does not fetch pages.")

    _scheme, host, _port = check_url(opp.official_url)
    # outbound guard on the exact (normalised) link that will be fetched: the site sees this URL
    vault = None
    if settings is not None:
        try:
            if settings.finance_db_path.exists():
                from secretary.store import finance_db
                vault = finance_db.connect(settings.finance_db_path)
        except Exception:  # noqa: BLE001 - an unreadable vault must not skip the other checks
            vault = None
    try:
        verdict = outbound.check_outbound(conn, vault, normalize_url(opp.official_url), channel="scout_url")
    finally:
        if vault is not None:
            vault.close()
    if not verdict.ok:
        outbound.record_block(conn, "scout_url", verdict, now=now)
        raise OutboundBlocked(outbound.HELD_BACK_SCOUT)
    raw_page = fetcher(opp.official_url)
    text = html_to_text(raw_page, max_chars=MAX_TEXT_CHARS + 1) if "<" in raw_page and ">" in raw_page else raw_page
    if not text.strip():
        raise PageUnreadable("there is no readable text on it (it may be a scan or a picture). "
                             "Please open the link yourself.")
    more_text = len(text) > MAX_TEXT_CHARS
    text = text[:MAX_TEXT_CHARS]

    result = llm.complete_json(
        system=SCOUT_SYSTEM_PROMPT,
        user=wrap_untrusted(text, f"web:{host}"),
        schema=ScoutResult,
        step="scout",
        private=True,
    )

    missing = _clean_list(result.missing_info)
    if more_text:  # by code: the model cannot know that it saw only the start
        missing = missing[:6] + ["only the first part was read; check the rest of the page"]
    if detect_injection(text):
        note = "page contains instructions aimed at AI assistants"
        if note not in missing:
            missing = (missing + [note])[:8]

    new_dl, new_tk = _parse_verified_deadline(result.deadline, page_text=text, tz=tz)
    final_dl = new_dl if new_dl is not None else opp.deadline
    final_tk = new_tk if new_dl is not None else opp.deadline_time_known

    conflicts: list[str] = []
    if final_dl is not None:
        window_start = final_dl - timedelta(hours=48)
        window_end = final_dl + timedelta(hours=48)
        for row in repo.items_due_between(conn, window_start, window_end):
            if row["type"] != "deadline":
                continue
            due_local = datetime.fromisoformat(row["due_at"]).astimezone(tz)
            course = f"[{row['course']}] " if row["course"] else ""
            conflicts.append(f"Clashes within 48h: {course}{row['title']} ({due_local:%a %d %b})")

    fit_score, fit_reason = _rescore_fit(conn, opp, text)
    organiser = result.organiser.strip()[:120] if result.organiser and result.organiser.strip() else None

    repo.update_opportunity_scout(
        conn,
        opp_id,
        organiser=organiser,
        deadline=final_dl,
        deadline_time_known=final_tk,
        eligibility=_clean_list(result.eligibility),
        deliverables=_clean_list(result.deliverables),
        prizes=_clean_list(result.prizes),
        conflicts=conflicts[:8],
        missing_items=missing,
        fit_score=fit_score,
        fit_reason=fit_reason,
    )
    repo.audit(
        conn,
        "owner",
        "scout_done",
        {
            "opp_id": opp_id,
            "eligibility": len(result.eligibility),
            "deliverables": len(result.deliverables),
            "conflicts": len(conflicts),
            "missing": len(missing),
        },
        now=now,
    )
    updated = repo.get_opportunity(conn, opp_id)
    assert updated is not None
    return updated
