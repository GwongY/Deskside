"""IMAP IDLE watcher for fast Gmail verification codes.

Design & invariants:
- One daemon thread and one read-only IMAP connection per saved Gmail account.
- Uses `imap-tools` (`MailBox` + `IdleManager`) for IMAP IDLE, with an injectable
  `imap_factory` so offline tests use a fake IMAP server.
- Strictly read-only: opens `INBOX` (and `\\Junk` on check-now) with `readonly=True`
  (`EXAMINE`) and fetches with `BODY.PEEK[]`. Never calls `STORE`, `COPY`, `MOVE`, or `EXPUNGE`.
- Skips messages larger than 1 MB. Never opens attachments or zip files.
- Renews IDLE every 4 minutes; after every wake-up and renewal, fetches all UIDs > last_uid.
- Exponential backoff (1, 2, 4, ..., 60s) on connection drop; resets UID on `UIDVALIDITY` change;
  stops retrying on refused password (auth error) and surfaces it in Settings.
- Records three timestamps: Date header (sent_at), INTERNALDATE (gmail_at), seen_at.
- Never runs when: setting is off, offline_mode is on, app is locked, agent is paused,
  sandbox_public is True, or `egress.is_installed()` is False (keeps tests offline).
- Exceptions are recorded by type name only; codes and passwords are never logged or stored.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Protocol

from secretary import secret_store
from secretary.codes.detect import find_code
from secretary.codes.store import CodeEntry, CodeStore
from secretary.collectors.gmail import IMAP_HOST, _LIST_LINE, _AnchorCollector, _clean_html_text, _part_text, _quote
from secretary.safety import egress, phishing
from secretary.store import repo, vault_lock
from secretary.store.db import connect

SETTING_KEY = "codes_enabled"
MAX_MESSAGE_BYTES = 1_048_576  # 1 MB
CONNECT_TIMEOUT_S = 20.0
IDLE_RENEW_S = 240.0  # 4 minutes
IDLE_POLL_SLICE_S = 0.25
INITIAL_LOOKBACK_S = 600  # 10 minutes
SPAM_LOOKBACK_S = 900  # 15 minutes
CHECK_NOW_COOLDOWN_S = 5.0
BACKOFF_MAX_S = 60.0
MAX_LOOKBACK_UIDS = 25

_SIZE_RE = re.compile(rb"RFC822\.SIZE\s+(\d+)", re.IGNORECASE)
_INTERNALDATE_RE = re.compile(rb'INTERNALDATE\s+"([^"]+)"', re.IGNORECASE)


class IdleImapLike(Protocol):
    """Minimal read-only IMAP + IDLE interface implemented by `_ImapToolsAdapter` and test fakes."""

    def login(self, user: str, password: str) -> None: ...
    def select_readonly(self, folder: str) -> tuple[str, str | None]: ...
    def list_folders(self) -> tuple[str, list[Any]]: ...
    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]: ...
    def idle_start(self) -> None: ...
    def idle_poll(self, timeout: float) -> list[bytes]: ...
    def idle_stop(self) -> None: ...
    def logout(self) -> None: ...


class AuthError(Exception):
    """Raised when Gmail refuses the address or app password."""


class _ImapToolsAdapter:
    """Thin read-only adapter over `imap_tools.MailBox` + `IdleManager`."""

    def __init__(self, host: str, timeout: float = CONNECT_TIMEOUT_S) -> None:
        from imap_tools import MailBox

        self._mb = MailBox(host, timeout=timeout)

    def login(self, user: str, password: str) -> None:
        from imap_tools.errors import MailboxLoginError

        try:
            # initial_folder=None prevents imap_tools from opening INBOX read-write (SELECT).
            self._mb.login(user, "".join((password or "").split()), initial_folder=None)
        except (MailboxLoginError, imaplib.IMAP4.error) as exc:
            raise AuthError(type(exc).__name__) from None

    def select_readonly(self, folder: str) -> tuple[str, str | None]:
        typ, _ = self._mb.folder.set(folder, readonly=True)
        uv_typ, uv_data = self._mb.client.response("UIDVALIDITY")
        uidvalidity: str | None = None
        if uv_data and uv_data[0] is not None:
            raw = uv_data[0]
            uidvalidity = raw.decode("ascii", "replace") if isinstance(raw, bytes) else str(raw)
        return str(typ), uidvalidity

    def list_folders(self) -> tuple[str, list[Any]]:
        typ, lines = self._mb.client.list()
        return str(typ), list(lines or [])

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        cmd = command.upper()
        if cmd not in ("SEARCH", "FETCH"):
            raise RuntimeError(f"Refused non-read-only IMAP UID command: {cmd}")
        typ, data = self._mb.client.uid(cmd, *args)
        return str(typ), list(data or [])

    def idle_start(self) -> None:
        self._mb.idle.start()

    def idle_poll(self, timeout: float) -> list[bytes]:
        return list(self._mb.idle.poll(timeout=timeout) or [])

    def idle_stop(self) -> None:
        self._mb.idle.stop()

    def logout(self) -> None:
        try:
            self._mb.logout()
        except Exception:  # noqa: BLE001
            pass


def _default_imap_factory(host: str, timeout: float) -> IdleImapLike:
    return _ImapToolsAdapter(host, timeout=timeout)


def _parse_internaldate(raw_header: bytes) -> datetime | None:
    m = _INTERNALDATE_RE.search(raw_header)
    if not m:
        return None
    text = m.group(1).decode("ascii", "replace")
    try:
        dt = parsedate_to_datetime(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        tup = imaplib.Internaldate2tuple(b'INTERNALDATE "' + m.group(1) + b'"')
        if tup is not None:
            return datetime.fromtimestamp(time.mktime(tup), tz=timezone.utc)
    except Exception:  # noqa: BLE001
        pass
    return None


def _parse_size(raw_header: bytes) -> int | None:
    m = _SIZE_RE.search(raw_header)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _extract_body_no_attachments(msg: EmailMessage) -> tuple[str, str]:
    """Read plain and/or HTML body text only. Never opens or decodes attachments."""
    plain = ""
    html = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        raw_text = _part_text(part)
        if part.get_content_subtype() == "html":
            html = raw_text
            plain = _clean_html_text(raw_text)
        else:
            plain = "\n".join(line.rstrip() for line in raw_text.strip().splitlines())
    html_part = msg.get_body(preferencelist=("html",))
    if html_part is not None and not html:
        html = _part_text(html_part)
    return plain, html


def _lightweight_meta(msg: EmailMessage, sender: str, plain_body: str, html_body: str) -> dict[str, Any]:
    """Build phishing metadata from headers, links, and attachment filenames ONLY (never opens attachments)."""
    links: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def keep(rec: dict[str, str] | None) -> None:
        if rec and (rec["text"], rec["host"]) not in seen and len(links) < phishing.MAX_LINKS:
            seen.add((rec["text"], rec["host"]))
            links.append(rec)

    if html_body:
        collector = _AnchorCollector()
        try:
            collector.feed(html_body[:200_000])
            collector.close()
        except Exception:  # noqa: BLE001
            pass
        for text, href in collector.anchors:
            keep(phishing.link_record(text, href))
    else:
        for rec in phishing.links_from_text(plain_body):
            keep(rec)

    attachments: list[dict[str, Any]] = []
    for part in msg.walk():
        if part.is_multipart() or len(attachments) >= phishing.MAX_ATTACHMENTS:
            continue
        try:
            name = str(part.get_filename() or "").strip()
        except Exception:  # noqa: BLE001
            name = ""
        if name:
            attachments.append({"name": name[:120], "inner": []})

    reply_to = ""
    try:
        reply_to = parseaddr(str(msg.get("Reply-To") or ""))[1].rsplit("@", 1)[-1]
    except Exception:  # noqa: BLE001
        reply_to = ""
    from_addr = parseaddr(sender)[1]
    return {
        "v": 1,
        "from_domain": phishing.clean_host(from_addr.rsplit("@", 1)[-1]) if "@" in from_addr else "",
        "reply_to_domain": phishing.clean_host(reply_to) or None,
        "links": links,
        "attachments": attachments,
    }


def _junk_folder(conn: IdleImapLike) -> str | None:
    """Find the Spam/Junk folder by its \\Junk IMAP flag."""
    typ, lines = conn.list_folders()
    if typ != "OK":
        return None
    for line in lines or []:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        m = _LIST_LINE.match(text)
        if m and "\\Junk" in m.group("flags").split():
            name = m.group("name").strip()
            return name if name.startswith('"') else _quote(name)
    return None


def _parse_uid_search(data: list[Any]) -> list[int]:
    if not data or not data[0]:
        return []
    raw = data[0]
    tokens = raw.split() if isinstance(raw, (bytes, str)) else []
    out: list[int] = []
    for tok in tokens:
        try:
            out.append(int(tok))
        except ValueError:
            continue
    return sorted(out)


def _all_uids(conn: IdleImapLike) -> list[int]:
    typ, data = conn.uid("SEARCH", "ALL")
    if typ != "OK":
        return []
    return _parse_uid_search(data)


def _uids_since(conn: IdleImapLike, last_uid: int) -> list[int]:
    """Fetch UIDs strictly greater than `last_uid` using a targeted UID range search, falling back to ALL."""
    if last_uid > 0:
        try:
            typ, data = conn.uid("SEARCH", "UID", f"{last_uid + 1}:*")
            if typ == "OK":
                # RFC 3501: `UID N:*` always includes the highest UID even if <= last_uid; filter strictly.
                return [u for u in _parse_uid_search(data) if u > last_uid]
        except Exception:  # noqa: BLE001 - fall back cleanly if server/fake rejects UID range search
            pass
    return [u for u in _all_uids(conn) if u > last_uid]


def _fetch_size_and_date(conn: IdleImapLike, uid: int) -> tuple[int | None, datetime | None]:
    typ, parts = conn.uid("FETCH", str(uid), "(RFC822.SIZE INTERNALDATE)")
    if typ != "OK" or not parts:
        return None, None
    blob = b" ".join(
        p if isinstance(p, bytes) else (p[0] if isinstance(p, tuple) and p and isinstance(p[0], bytes) else b"")
        for p in parts
    )
    return _parse_size(blob), _parse_internaldate(blob)


def _fetch_raw_body(conn: IdleImapLike, uid: int) -> bytes | None:
    typ, parts = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")
    if typ != "OK" or not parts:
        return None
    for p in parts:
        if isinstance(p, tuple) and len(p) > 1 and isinstance(p[1], (bytes, bytearray)):
            return bytes(p[1])
    return None


def _process_raw_email(
    raw: bytes,
    *,
    account_address: str,
    gmail_at: datetime | None,
    seen_at: datetime,
    found_in_spam: bool,
    store: CodeStore,
) -> CodeEntry | None:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject") or "").strip()
    sender_raw = str(msg.get("From") or "").strip()
    sender_name, sender_addr = parseaddr(sender_raw)
    sender_name = sender_name.strip() or sender_addr or sender_raw or "Unknown"
    sender_addr = sender_addr.strip() or sender_raw

    sent_at: datetime | None = None
    if msg.get("Date"):
        try:
            dt = parsedate_to_datetime(str(msg["Date"]))
            sent_at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            sent_at = None

    plain_body, html_body = _extract_body_no_attachments(msg)
    found = find_code(sender_raw, subject, plain_body or html_body)
    if found is None:
        return None

    meta = _lightweight_meta(msg, sender_raw, plain_body, html_body)
    warnings = phishing.assess_message(sender_raw, subject, plain_body, meta)
    high = phishing.has_high(warnings)
    reasons = tuple(w.reason_en for w in warnings if w.severity == phishing.HIGH)[:3]

    return store.add(
        code=found.code,
        sender_name=sender_name,
        sender_address=sender_addr,
        account_address=account_address,
        sent_at=sent_at,
        gmail_at=gmail_at,
        seen_at=seen_at,
        expires_in_seconds=found.expires_in_seconds,
        high_warning=high,
        warning_reasons=reasons,
        found_in_spam=found_in_spam,
    )


@dataclass
class AccountState:
    address: str
    status: str = "off"  # off | connecting | watching | reconnecting | auth_error | error
    detail: str = ""
    last_error_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "status": self.status,
            "detail": self.detail,
            "last_error_type": self.last_error_type,
        }


class _AccountWorker:
    """One thread and one read-only IMAP IDLE connection for a single Gmail account."""

    def __init__(
        self,
        *,
        address: str,
        password: str,
        store: CodeStore,
        imap_factory: Callable[[str, float], IdleImapLike],
        now_fn: Callable[[], datetime],
        idle_renew_s: float = IDLE_RENEW_S,
        poll_slice_s: float = IDLE_POLL_SLICE_S,
        initial_backoff_s: float = 1.0,
        max_backoff_s: float = BACKOFF_MAX_S,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
    ) -> None:
        self.address = address
        self._password = password
        self._store = store
        self._imap_factory = imap_factory
        self._now_fn = now_fn
        self._idle_renew_s = idle_renew_s
        self._poll_slice_s = poll_slice_s
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._connect_timeout_s = connect_timeout_s

        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = AccountState(address=address, status="connecting", detail="Connecting to Gmail...")
        self._last_uid: int | None = None
        self._uidvalidity: str | None = None
        self._thread = threading.Thread(target=self._run, name=f"codes-idle-{address}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float = 3.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def state(self) -> AccountState:
        with self._lock:
            return AccountState(
                address=self._state.address,
                status=self._state.status,
                detail=self._state.detail,
                last_error_type=self._state.last_error_type,
            )

    def _set_state(self, status: str, detail: str, error_type: str | None = None) -> None:
        with self._lock:
            self._state.status = status
            self._state.detail = detail
            self._state.last_error_type = error_type

    def _fetch_uids(
        self,
        conn: IdleImapLike,
        uids: list[int],
        *,
        min_internaldate: datetime | None = None,
        found_in_spam: bool = False,
    ) -> None:
        for uid in uids:
            if self._stop.is_set():
                return
            size, internaldate = _fetch_size_and_date(conn, uid)
            if size is not None and size > MAX_MESSAGE_BYTES:
                continue
            if min_internaldate is not None and internaldate is not None and internaldate < min_internaldate:
                continue
            raw = _fetch_raw_body(conn, uid)
            if not raw or len(raw) > MAX_MESSAGE_BYTES:
                continue
            _process_raw_email(
                raw,
                account_address=self.address,
                gmail_at=internaldate,
                seen_at=self._now_fn(),
                found_in_spam=found_in_spam,
                store=self._store,
            )

    def _run(self) -> None:
        backoff = self._initial_backoff_s
        while not self._stop.is_set():
            conn: IdleImapLike | None = None
            try:
                self._set_state("connecting", "Connecting to Gmail...")
                conn = self._imap_factory(IMAP_HOST, self._connect_timeout_s)
                conn.login(self.address, self._password)
                typ, uidvalidity = conn.select_readonly("INBOX")
                if typ != "OK":
                    raise imaplib.IMAP4.error("INBOX open failed")

                uids = _all_uids(conn)
                highest = uids[-1] if uids else 0

                if self._last_uid is None:
                    # First connect: remember highest UID and look back 10 minutes once.
                    self._uidvalidity = uidvalidity
                    cutoff = self._now_fn() - timedelta(seconds=INITIAL_LOOKBACK_S)
                    recent = uids[-MAX_LOOKBACK_UIDS:]
                    self._fetch_uids(conn, recent, min_internaldate=cutoff)
                    self._last_uid = highest
                elif uidvalidity is not None and self._uidvalidity is not None and uidvalidity != self._uidvalidity:
                    # UIDVALIDITY changed: reset to current highest UID (do not re-scan old mail).
                    self._uidvalidity = uidvalidity
                    self._last_uid = highest
                else:
                    # Reconnect with same UIDVALIDITY: fetch all UIDs missed while disconnected.
                    if uidvalidity is not None:
                        self._uidvalidity = uidvalidity
                    missed = [u for u in uids if u > self._last_uid]
                    if missed:
                        self._fetch_uids(conn, missed)
                        self._last_uid = max(self._last_uid, missed[-1])

                backoff = self._initial_backoff_s
                self._set_state("watching", "Watching inbox")

                while not self._stop.is_set():
                    conn.idle_start()
                    idle_deadline = time.monotonic() + self._idle_renew_s
                    try:
                        while not self._stop.is_set() and time.monotonic() < idle_deadline:
                            slice_t = min(self._poll_slice_s, max(0.05, idle_deadline - time.monotonic()))
                            resps = conn.idle_poll(slice_t)
                            if resps:
                                break
                    finally:
                        conn.idle_stop()

                    if self._stop.is_set():
                        break

                    # After every wake-up and every 4-minute renewal, fetch only UIDs above last_uid.
                    new_uids = _uids_since(conn, self._last_uid or 0)
                    if new_uids:
                        self._fetch_uids(conn, new_uids)
                        self._last_uid = max(self._last_uid or 0, new_uids[-1])
            except AuthError as exc:
                self._set_state(
                    "auth_error",
                    "Google refused this address or app password. Update it in Settings, Mail account.",
                    error_type=str(exc) or "AuthError",
                )
                return  # Do not keep retrying on refused password.
            except Exception as exc:  # noqa: BLE001 - record exception by type only
                if self._stop.is_set():
                    return
                err_type = type(exc).__name__
                self._set_state("reconnecting", f"Connection dropped ({err_type}). Reconnecting...", error_type=err_type)
                self._stop.wait(backoff)
                backoff = min(self._max_backoff_s, backoff * 2.0)
            finally:
                if conn is not None:
                    try:
                        conn.logout()
                    except Exception:  # noqa: BLE001
                        pass


class CodesWatcherManager:
    """Manages per-account IMAP IDLE workers, enable/disable state, and check-now."""

    def __init__(
        self,
        *,
        db_path: Path | str,
        settings: Any,
        store: CodeStore,
        sandbox_public: bool = False,
        imap_factory: Callable[[str, float], IdleImapLike] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        require_egress: bool = True,
        idle_renew_s: float = IDLE_RENEW_S,
        poll_slice_s: float = IDLE_POLL_SLICE_S,
        initial_backoff_s: float = 1.0,
        max_backoff_s: float = BACKOFF_MAX_S,
        check_now_cooldown_s: float = CHECK_NOW_COOLDOWN_S,
    ) -> None:
        self._db_path = Path(db_path)
        self._data_dir = self._db_path.parent
        self._settings = settings
        self._store = store
        self._sandbox_public = sandbox_public
        self._imap_factory = imap_factory or _default_imap_factory
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._require_egress = require_egress
        self._idle_renew_s = idle_renew_s
        self._poll_slice_s = poll_slice_s
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._check_now_cooldown_s = check_now_cooldown_s

        self._lock = threading.Lock()
        self._workers: dict[str, _AccountWorker] = {}
        self._worker_passwords: dict[str, str] = {}
        self._last_check_now: float = 0.0
        self._stopped = False

    def is_enabled(self) -> bool:
        if self._sandbox_public:
            return False
        if vault_lock.is_campus_locked(self._data_dir):
            return False
        try:
            conn = connect(self._db_path)
            try:
                return repo.get_setting(conn, SETTING_KEY) == "1"
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return False

    def set_enabled(self, enabled: bool) -> bool:
        if self._sandbox_public:
            return False
        conn = connect(self._db_path)
        try:
            repo.set_setting(conn, SETTING_KEY, "1" if enabled else "0")
            conn.commit()
        finally:
            conn.close()
        if enabled:
            self.sync_accounts()
        else:
            self.stop_all(clear_store=False)
        return enabled

    def _is_paused(self) -> bool:
        try:
            conn = connect(self._db_path)
            try:
                return repo.is_paused(conn)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return False

    def can_run(self) -> tuple[bool, str]:
        if self._stopped:
            return False, "stopped"
        if self._sandbox_public:
            return False, "sandbox"
        if self._require_egress and not egress.is_installed():
            return False, "egress_not_installed"
        if getattr(self._settings, "offline_mode", False) or egress.is_offline():
            return False, "offline"
        if vault_lock.is_locked(self._data_dir) or vault_lock.is_campus_locked(self._data_dir):
            return False, "locked"
        if not self.is_enabled():
            return False, "disabled"
        if self._is_paused():
            return False, "paused"
        return True, "ok"

    def sync_accounts(self) -> None:
        """Start workers for added/updated accounts and stop workers for removed accounts or when paused/off."""
        allowed, _reason = self.can_run()
        if not allowed:
            self.stop_all(clear_store=False)
            return

        accounts = secret_store.mail_accounts(self._settings)
        desired = {addr.strip().lower(): (addr.strip(), pw) for addr, pw in accounts if addr.strip() and pw}

        to_join: list[_AccountWorker] = []
        with self._lock:
            # Stop removed accounts or accounts whose password changed
            for key in list(self._workers.keys()):
                if key not in desired or self._worker_passwords.get(key) != desired[key][1]:
                    w = self._workers.pop(key)
                    self._worker_passwords.pop(key, None)
                    w.stop()
                    to_join.append(w)
            # Start new accounts
            for key, (addr, pw) in desired.items():
                if key not in self._workers:
                    worker = _AccountWorker(
                        address=addr,
                        password=pw,
                        store=self._store,
                        imap_factory=self._imap_factory,
                        now_fn=self._now_fn,
                        idle_renew_s=self._idle_renew_s,
                        poll_slice_s=self._poll_slice_s,
                        initial_backoff_s=self._initial_backoff_s,
                        max_backoff_s=self._max_backoff_s,
                    )
                    self._workers[key] = worker
                    self._worker_passwords[key] = pw
                    worker.start()

        for w in to_join:
            w.join(timeout=3.0)

    def stop_all(self, *, clear_store: bool = False, shutdown: bool = False) -> None:
        with self._lock:
            if shutdown:
                self._stopped = True
            workers = list(self._workers.values())
            self._workers.clear()
            self._worker_passwords.clear()
        for w in workers:
            w.stop()
        for w in workers:
            w.join(timeout=3.0)
        if clear_store:
            self._store.clear()

    def on_lock(self) -> None:
        """Stop all watchers and clear all codes from memory when the app locks."""
        self.stop_all(clear_store=True, shutdown=False)

    def account_states(self) -> list[dict[str, Any]]:
        """Current status for every saved Gmail account."""
        allowed, reason = self.can_run()
        accounts = secret_store.mail_accounts(self._settings)
        out: list[dict[str, Any]] = []
        with self._lock:
            workers = dict(self._workers)
        for addr, _pw in accounts:
            key = addr.strip().lower()
            w = workers.get(key)
            if w is not None:
                out.append(w.state().to_dict())
            else:
                detail = {
                    "disabled": "Off",
                    "offline": "Offline mode is on",
                    "locked": "App is locked",
                    "paused": "Agent is paused",
                    "sandbox": "Off in public sandbox",
                    "egress_not_installed": "Off",
                }.get(reason, "Not running")
                out.append(AccountState(address=addr.strip(), status="off", detail=detail).to_dict())
        return out

    def check_now_cooldown_remaining(self) -> float:
        with self._lock:
            elapsed = time.monotonic() - self._last_check_now
        rem = self._check_now_cooldown_s - elapsed
        return max(0.0, rem)

    def check_now(self) -> dict[str, Any]:
        """Check each account's INBOX (last 10 min) and \\Junk Spam folder (last 15 min) immediately."""
        allowed, reason = self.can_run()
        if not allowed and reason not in ("disabled",):
            return {"ok": False, "checked": 0, "found": 0, "reason": reason}
        if not self.is_enabled():
            return {"ok": False, "checked": 0, "found": 0, "reason": "disabled"}

        with self._lock:
            now_m = time.monotonic()
            if self._last_check_now and (now_m - self._last_check_now) < self._check_now_cooldown_s:
                rem = round(self._check_now_cooldown_s - (now_m - self._last_check_now), 1)
                return {"ok": False, "rate_limited": True, "retry_after_s": rem}
            self._last_check_now = now_m

        accounts = secret_store.mail_accounts(self._settings)
        checked = 0
        found_count = 0
        errors: list[dict[str, str]] = []

        with self._lock:
            auth_failed_keys = {
                k for k, w in self._workers.items() if w.state().status == "auth_error"
            }

        for addr, pw in accounts:
            if addr.strip().lower() in auth_failed_keys:
                continue
            conn: IdleImapLike | None = None
            try:
                conn = self._imap_factory(IMAP_HOST, CONNECT_TIMEOUT_S)
                conn.login(addr, pw)
                checked += 1

                # 1. Check INBOX (last 10 minutes)
                typ, _ = conn.select_readonly("INBOX")
                if typ == "OK":
                    cutoff_inbox = self._now_fn() - timedelta(seconds=INITIAL_LOOKBACK_S)
                    for uid in _all_uids(conn)[-MAX_LOOKBACK_UIDS:]:
                        size, internaldate = _fetch_size_and_date(conn, uid)
                        if size is not None and size > MAX_MESSAGE_BYTES:
                            continue
                        if internaldate is not None and internaldate < cutoff_inbox:
                            continue
                        raw = _fetch_raw_body(conn, uid)
                        if not raw or len(raw) > MAX_MESSAGE_BYTES:
                            continue
                        entry = _process_raw_email(
                            raw,
                            account_address=addr,
                            gmail_at=internaldate,
                            seen_at=self._now_fn(),
                            found_in_spam=False,
                            store=self._store,
                        )
                        if entry is not None:
                            found_count += 1

                # 2. Check Spam (\Junk) for the last 15 minutes
                junk = _junk_folder(conn)
                if junk:
                    typ_j, _ = conn.select_readonly(junk)
                    if typ_j == "OK":
                        cutoff_spam = self._now_fn() - timedelta(seconds=SPAM_LOOKBACK_S)
                        for uid in _all_uids(conn)[-MAX_LOOKBACK_UIDS:]:
                            size, internaldate = _fetch_size_and_date(conn, uid)
                            if size is not None and size > MAX_MESSAGE_BYTES:
                                continue
                            if internaldate is not None and internaldate < cutoff_spam:
                                continue
                            raw = _fetch_raw_body(conn, uid)
                            if not raw or len(raw) > MAX_MESSAGE_BYTES:
                                continue
                            entry = _process_raw_email(
                                raw,
                                account_address=addr,
                                gmail_at=internaldate,
                                seen_at=self._now_fn(),
                                found_in_spam=True,
                                store=self._store,
                            )
                            if entry is not None:
                                found_count += 1
            except AuthError as exc:
                errors.append({"address": addr, "error": str(exc) or "AuthError"})
            except Exception as exc:  # noqa: BLE001 - record exception type only
                errors.append({"address": addr, "error": type(exc).__name__})
            finally:
                if conn is not None:
                    try:
                        conn.logout()
                    except Exception:  # noqa: BLE001
                        pass

        return {"ok": True, "checked": checked, "found": found_count, "errors": errors}
