"""Part 0 probe: check whether Windows lets this app read WhatsApp and SMS notifications.

Run from the repo root:
    C:\\AI Agent Challenge\\.venv\\Scripts\\python.exe scripts/check_phone_messages.py

Privacy rule: this script NEVER prints, logs, or saves any notification text.
It prints ONLY:
- app display name and app id (AUMID)
- number of text lines
- length of each text line
- whether your made-up phrase was found: whole, cut, or not found
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import time
from typing import Any, Awaitable, Callable, Iterable


@dataclasses.dataclass(frozen=True)
class NotificationSummary:
    notif_id: int
    app_name: str
    app_id: str
    line_count: int
    line_lengths: tuple[int, ...]
    phrase_status: str  # "whole" | "cut" | "not found"


def _normalize(text: str) -> str:
    return " ".join((text or "").casefold().split())


def match_phrase(lines: Iterable[str], phrase: str) -> str:
    """Return 'whole', 'cut', or 'not found' without returning any notification text."""
    needle = _normalize(phrase)
    if not needle:
        return "not found"

    norm_lines = [_normalize(line) for line in lines if line]
    if not norm_lines:
        return "not found"

    joined = " ".join(norm_lines)
    if needle in joined:
        return "whole"

    # Check if a meaningful leading prefix of the phrase appears (e.g. truncated by Windows).
    min_prefix = min(len(needle), max(4, min(8, (len(needle) + 1) // 2)))
    for length in range(len(needle) - 1, min_prefix - 1, -1):
        prefix = needle[:length].rstrip()
        if len(prefix) < min_prefix:
            continue
        if any(prefix in line for line in norm_lines) or prefix in joined:
            return "cut"

    return "not found"


def extract_text_lines(notif: Any) -> list[str]:
    """Read text elements from a WinRT UserNotification (kept in memory only)."""
    inner = getattr(notif, "notification", None)
    visual = getattr(inner, "visual", None)
    if visual is None:
        return []

    bindings: list[Any] = []
    try:
        from winrt.windows.ui.notifications import KnownNotificationBindings

        toast_binding = visual.get_binding(KnownNotificationBindings.toast_generic)
        if toast_binding is not None:
            bindings.append(toast_binding)
    except Exception:
        pass

    if not bindings:
        raw_bindings = getattr(visual, "bindings", None) or []
        bindings.extend(raw_bindings)

    lines: list[str] = []
    for binding in bindings:
        try:
            elements = binding.get_text_elements() or []
        except Exception:
            continue
        for elem in elements:
            text = getattr(elem, "text", None)
            if isinstance(text, str) and text:
                lines.append(text)
    return lines


def summarize_notification(notif: Any, phrase: str) -> NotificationSummary:
    """Build a text-free summary of a single UserNotification."""
    notif_id = int(getattr(notif, "id", 0) or 0)
    app_info = getattr(notif, "app_info", None)
    display_info = getattr(app_info, "display_info", None) if app_info is not None else None

    app_name = str(getattr(display_info, "display_name", "") or "").strip() or "(unknown)"
    aumid = str(getattr(app_info, "app_user_model_id", "") or "").strip() if app_info is not None else ""
    raw_id = str(getattr(app_info, "id", "") or "").strip() if app_info is not None else ""
    app_id = aumid or raw_id or "(unknown)"

    lines = extract_text_lines(notif)
    lengths = tuple(len(line) for line in lines)
    status = match_phrase(lines, phrase)
    return NotificationSummary(
        notif_id=notif_id,
        app_name=app_name,
        app_id=app_id,
        line_count=len(lines),
        line_lengths=lengths,
        phrase_status=status,
    )


def format_summary(rec: NotificationSummary, elapsed_s: float) -> str:
    """Format a summary line; guaranteed never to include notification text."""
    return (
        f"[+{int(elapsed_s):03d}s] "
        f"id={rec.notif_id} | "
        f"app={rec.app_name!r} | "
        f"app_id={rec.app_id!r} | "
        f"lines={rec.line_count} | "
        f"lengths={list(rec.line_lengths)} | "
        f"phrase={rec.phrase_status}"
    )


async def poll_notifications(
    fetch_notifications: Callable[[], Awaitable[Iterable[Any]]],
    phrase: str,
    *,
    duration_s: float = 120.0,
    interval_s: float = 2.0,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    emit: Callable[[str], None] = print,
) -> list[NotificationSummary]:
    """Poll notifications every `interval_s` seconds for `duration_s` seconds (no event subscription)."""
    start = monotonic()
    deadline = start + duration_s
    seen_keys: set[NotificationSummary] = set()
    recorded: list[NotificationSummary] = []

    while True:
        elapsed = max(0.0, monotonic() - start)
        notifications = await fetch_notifications()
        for notif in notifications or ():
            rec = summarize_notification(notif, phrase)
            if rec not in seen_keys:
                seen_keys.add(rec)
                recorded.append(rec)
                emit(format_summary(rec, elapsed))

        now = monotonic()
        if now >= deadline:
            break
        await sleep(min(interval_s, max(0.0, deadline - now)))

    return recorded


async def _run_live(phrase: str, duration_s: float, interval_s: float) -> int:
    if sys.platform != "win32":
        print("This check only runs on Windows.")
        return 1

    from winrt.windows.ui.notifications import NotificationKinds
    from winrt.windows.ui.notifications.management import (
        UserNotificationListener,
        UserNotificationListenerAccessStatus,
    )

    listener = UserNotificationListener.current
    status = await listener.request_access_async()
    status_name = getattr(status, "name", str(status))
    print(f"Notification access status: {status_name}")

    if status != UserNotificationListenerAccessStatus.ALLOWED:
        print(
            "Access was not granted. Open Windows Settings -> Privacy & security -> "
            "Notifications, allow notification access, and run this script again."
        )
        return 1

    print(
        f"Listening for {int(duration_s)}s (polling every {interval_s:g}s; no event hook). "
        "Send your test messages now. Press Ctrl+C to stop early."
    )

    async def _fetch() -> Iterable[Any]:
        return await listener.get_notifications_async(NotificationKinds.TOAST)

    try:
        records = await poll_notifications(
            _fetch,
            phrase,
            duration_s=duration_s,
            interval_s=interval_s,
        )
    except KeyboardInterrupt:
        print("\nStopped early.")
        return 0

    apps = sorted({(r.app_name, r.app_id) for r in records})
    whole = sum(1 for r in records if r.phrase_status == "whole")
    cut = sum(1 for r in records if r.phrase_status == "cut")
    missed = sum(1 for r in records if r.phrase_status == "not found")
    print(
        f"\nDone. Distinct notifications seen: {len(records)} "
        f"(whole={whole}, cut={cut}, not found={missed})."
    )
    if apps:
        print("Apps seen:")
        for name, app_id in apps:
            print(f"  - {name!r}: {app_id!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check Windows notification access for WhatsApp and SMS (prints no message text)."
    )
    parser.add_argument(
        "--phrase",
        default="",
        help="Made-up phrase to look for (if omitted, you will be prompted).",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=120.0,
        help="How many seconds to poll (default: 120).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Polling interval in seconds (default: 2).",
    )
    args = parser.parse_args(argv)

    phrase = args.phrase.strip()
    if not phrase:
        try:
            phrase = input("Type a made-up phrase to send to yourself: ").strip()
        except EOFError:
            phrase = ""
    if not phrase:
        print("A non-empty made-up phrase is required.")
        return 2

    return asyncio.run(_run_live(phrase, args.seconds, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
