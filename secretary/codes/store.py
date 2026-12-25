"""Memory-only store for live verification codes.

Hard privacy rules:
- Held in RAM only (protected by a lock, max 10 entries).
- Never written to SQLite, logs, audit, telemetry, exports, Discord, or LLM input.
- Removed at stated expiry or 10 minutes after arrival (whichever is sooner), on Dismiss,
  on vault lock, and on shutdown.
- `repr()` of an entry never exposes the code.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4

MAX_ENTRIES = 10
MAX_TTL_SECONDS = 600  # 10 minutes hard ceiling


@dataclass
class CodeEntry:
    id: str
    code: str = field(repr=False)
    sender_name: str
    sender_address: str
    account_address: str
    sent_at: datetime | None
    gmail_at: datetime | None
    seen_at: datetime
    expires_at: datetime
    high_warning: bool = False
    warning_reasons: tuple[str, ...] = ()
    found_in_spam: bool = False

    def __repr__(self) -> str:
        return (
            f"CodeEntry(id={self.id!r}, sender_address={self.sender_address!r}, "
            f"account_address={self.account_address!r}, high_warning={self.high_warning!r}, "
            f"found_in_spam={self.found_in_spam!r})"
        )

    def to_api_dict(self, *, now: datetime) -> dict[str, Any]:
        remaining = max(0, int((self.expires_at - now).total_seconds()))
        sender_to_gmail_s: int | None = None
        if self.sent_at is not None and self.gmail_at is not None:
            diff = int((self.gmail_at - self.sent_at).total_seconds())
            if 0 <= diff <= 86400:
                sender_to_gmail_s = diff
        gmail_to_app_s: int | None = None
        if self.gmail_at is not None:
            diff2 = int((self.seen_at - self.gmail_at).total_seconds())
            gmail_to_app_s = max(0, diff2)
        return {
            "id": self.id,
            "code": self.code,
            "sender_name": self.sender_name,
            "sender_address": self.sender_address,
            "account_address": self.account_address,
            "sent_at": self.sent_at.isoformat() if self.sent_at else None,
            "gmail_at": self.gmail_at.isoformat() if self.gmail_at else None,
            "seen_at": self.seen_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "expires_in_seconds": remaining,
            "sender_to_gmail_s": sender_to_gmail_s,
            "gmail_to_app_s": gmail_to_app_s,
            "high_warning": self.high_warning,
            "warning_reasons": list(self.warning_reasons),
            "found_in_spam": self.found_in_spam,
        }


class CodeStore:
    """Thread-safe RAM-only store holding at most `MAX_ENTRIES` active verification codes."""

    def __init__(
        self,
        *,
        now_fn: Callable[[], datetime] | None = None,
        on_added: Callable[[CodeEntry], None] | None = None,
        on_removed: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, CodeEntry] = {}
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._on_added = on_added
        self._on_removed = on_removed

    def _now(self, now: datetime | None = None) -> datetime:
        return now if now is not None else self._now_fn()

    def _prune_locked(self, now: datetime) -> list[str]:
        expired = [eid for eid, e in self._entries.items() if e.expires_at <= now]
        for eid in expired:
            self._entries.pop(eid, None)
        return expired

    def _notify_removed(self, ids: list[str]) -> None:
        if not ids or self._on_removed is None:
            return
        for eid in ids:
            try:
                self._on_removed(eid)
            except Exception:  # noqa: BLE001 - notifier failure must never break the store
                pass

    def add(
        self,
        *,
        code: str,
        sender_name: str,
        sender_address: str,
        account_address: str,
        sent_at: datetime | None,
        gmail_at: datetime | None,
        seen_at: datetime | None = None,
        expires_in_seconds: int | None = None,
        high_warning: bool = False,
        warning_reasons: tuple[str, ...] = (),
        found_in_spam: bool = False,
    ) -> CodeEntry:
        now = self._now(seen_at)
        ttl = MAX_TTL_SECONDS
        if expires_in_seconds is not None and expires_in_seconds > 0:
            ttl = min(MAX_TTL_SECONDS, int(expires_in_seconds))
        expires_at = now + timedelta(seconds=ttl)

        removed: list[str] = []
        created: CodeEntry | None = None
        with self._lock:
            removed.extend(self._prune_locked(now))
            # Avoid duplicate entries for the exact same active code on the same account/sender
            for existing in self._entries.values():
                if (
                    existing.code == code
                    and existing.account_address.lower() == account_address.lower()
                    and existing.sender_address.lower() == sender_address.lower()
                ):
                    return existing

            while len(self._entries) >= MAX_ENTRIES:
                oldest_id = min(self._entries, key=lambda k: self._entries[k].seen_at)
                self._entries.pop(oldest_id, None)
                removed.append(oldest_id)

            entry = CodeEntry(
                id=uuid4().hex[:12],
                code=code,
                sender_name=sender_name,
                sender_address=sender_address,
                account_address=account_address,
                sent_at=sent_at,
                gmail_at=gmail_at,
                seen_at=now,
                expires_at=expires_at,
                high_warning=high_warning,
                warning_reasons=tuple(warning_reasons),
                found_in_spam=found_in_spam,
            )
            self._entries[entry.id] = entry
            created = entry

        self._notify_removed(removed)
        if created is not None and self._on_added is not None:
            try:
                self._on_added(created)
            except Exception:  # noqa: BLE001 - notifier failure must never break the store
                pass
        assert created is not None
        return created

    def list_active(self, *, now: datetime | None = None) -> list[CodeEntry]:
        cur = self._now(now)
        with self._lock:
            removed = self._prune_locked(cur)
            entries = sorted(self._entries.values(), key=lambda e: e.seen_at, reverse=True)
        self._notify_removed(removed)
        return entries

    def get(self, entry_id: str, *, now: datetime | None = None) -> CodeEntry | None:
        cur = self._now(now)
        with self._lock:
            removed = self._prune_locked(cur)
            entry = self._entries.get(entry_id)
        self._notify_removed(removed)
        return entry

    def dismiss(self, entry_id: str) -> bool:
        with self._lock:
            existed = self._entries.pop(entry_id, None) is not None
        if existed:
            self._notify_removed([entry_id])
        return existed

    def prune_expired(self, *, now: datetime | None = None) -> list[str]:
        cur = self._now(now)
        with self._lock:
            removed = self._prune_locked(cur)
        self._notify_removed(removed)
        return removed

    def clear(self) -> list[str]:
        with self._lock:
            removed = list(self._entries.keys())
            self._entries.clear()
        self._notify_removed(removed)
        return removed
