"""General Windows toast notification helper (`windows-toasts`, Apache-2.0).

Shared by verification codes (`secretary/codes/notify.py`) and reminders (Part 4:
Home & life reminders, calendar reminders, and clash warnings).

Privacy rules:
- Clicking a reminder notification opens the app.
- Reminder text passed here MUST already be scrubbed of amounts, account numbers, and links.
- Locked-screen safe by default: callers pass count-only text unless `win_notify_show_titles` is on.
- If Windows blocks notifications, `BLOCKED_HINT` tells the owner in one line where to allow them.
"""
from __future__ import annotations

import ctypes
import os
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

APP_NAME = "Deskside"
APP_ID = "CampusSecretary.Reminders"  # so Windows shows the app's name and not "Command Prompt"
DESKTOP_EXE = "campus-secretary-desktop.exe"
REMINDER_GROUP = "campus_secretary_reminders"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
BLOCKED_HINT = (
    "Windows is blocking notifications. Turn them on in "
    "Settings > System > Notifications > Deskside."
)


def default_app_url(port: int = DEFAULT_PORT) -> str:
    return f"http://{DEFAULT_HOST}:{port}"


def is_app_window_foreground() -> bool:
    """Return True if the foreground window on Windows belongs to this process or its parent (Tauri)."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        fg_pid = int(pid.value)
        if not fg_pid:
            return False
        my_pid = os.getpid()
        parent_pid = os.getppid() if hasattr(os, "getppid") else 0
        return fg_pid in (my_pid, parent_pid)
    except Exception:  # noqa: BLE001
        return False


def open_command() -> list[str] | None:
    """What opens the app's own window, or brings the open one to the front. None when there is no window app."""
    from secretary.procutil import app_folder, frozen

    if frozen():  # the installed app: its window program is in a folder above this one
        exe = next((d / DESKTOP_EXE for d in list(Path(sys.executable).resolve().parents)[:4] if (d / DESKTOP_EXE).is_file()), None)
        return [str(exe)] if exe else None
    script = app_folder() / "scripts" / "open_app.py"
    built = any((app_folder() / "desktop" / "src-tauri" / "target" / k / DESKTOP_EXE).is_file() for k in ("release", "debug"))
    return [sys.executable, str(script)] if script.is_file() and built else None


def open_app_window(url: str | None = None) -> None:
    """Open or focus the app when a notification is clicked; without a window app, the page in the browser."""
    from secretary.procutil import NO_WINDOW

    try:
        cmd = open_command() if sys.platform == "win32" else None
        if cmd:
            subprocess.Popen(cmd, **NO_WINDOW)
        else:
            webbrowser.open(url or default_app_url())
    except Exception:  # noqa: BLE001
        pass


def register_app_id() -> str | None:
    """Tell Windows the name to show for our notifications (one key of this user). None when it cannot be written."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        return APP_ID
    except OSError:
        return None


class WindowsToaster:
    """Thin thread-safe wrapper around `windows_toasts.InteractableWindowsToaster`."""

    def __init__(self, *, app_name: str = APP_NAME, group: str = REMINDER_GROUP, own_id: bool = False) -> None:
        self._app_name = app_name
        self._own_id = own_id
        self._group = group
        self._lock = threading.Lock()
        self._toaster: Any = None
        self._active_toasts: dict[str, Any] = {}

    def _get_toaster(self) -> Any:
        if sys.platform != "win32":
            return None
        if self._toaster is not None:
            return self._toaster
        try:
            from windows_toasts import InteractableWindowsToaster

            app_id = register_app_id() if self._own_id else None
            self._toaster = (InteractableWindowsToaster(self._app_name, notifierAUMID=app_id) if app_id
                             else InteractableWindowsToaster(self._app_name))
            return self._toaster
        except Exception:  # noqa: BLE001 - optional on non-Windows or headless environments
            return None

    def show_toast(
        self,
        *,
        tag: str,
        lines: list[str],
        actions: tuple[Any, ...] = (),
        expiration_time: datetime | None = None,
        expires_on_reboot: bool = False,
        on_activated: Callable[[Any], None] | None = None,
        group: str | None = None,
    ) -> tuple[bool, str | None]:
        """Show one toast. Returns (ok, error_hint_if_failed)."""
        toaster = self._get_toaster()
        if toaster is None:
            return False, None if sys.platform != "win32" else BLOCKED_HINT
        try:
            from windows_toasts import Toast

            toast = Toast(
                text_fields=lines,
                actions=actions,
                tag=tag,
                group=group or self._group,
                expiration_time=expiration_time,
                expires_on_reboot=expires_on_reboot,
                on_activated=on_activated,
            )
            with self._lock:
                self._active_toasts[tag] = toast
            toaster.show_toast(toast)
            state = getattr(toaster, "notification_setting", None)  # Windows takes a blocked one without an error
            if str(getattr(state, "name", "enabled")).lower() != "enabled":
                return False, BLOCKED_HINT
            return True, None
        except Exception:  # noqa: BLE001 - toast failure must never break reminders
            return False, BLOCKED_HINT

    def remove(self, tag: str) -> None:
        with self._lock:
            toast = self._active_toasts.pop(tag, None)
        if toast is None:
            return
        toaster = self._get_toaster()
        if toaster is None:
            return
        try:
            toaster.remove_toast(toast)
        except Exception:  # noqa: BLE001
            pass

    def clear_all(self) -> None:
        with self._lock:
            toasts = list(self._active_toasts.values())
            self._active_toasts.clear()
        toaster = self._get_toaster()
        if toaster is None:
            return
        for toast in toasts:
            try:
                toaster.remove_toast(toast)
            except Exception:  # noqa: BLE001
                pass


class WindowsReminderNotifier:
    """Delivers Part 2 life reminders, calendar reminders, and clash warnings on Windows."""

    def __init__(
        self,
        *,
        toaster: WindowsToaster | None = None,
        on_open: Callable[[], None] | None = None,
        app_url: str | None = None,
    ) -> None:
        self._toaster = toaster or WindowsToaster(app_name=APP_NAME, group=REMINDER_GROUP, own_id=True)
        self._on_open = on_open or (lambda: open_app_window(app_url))

    def send(self, *, tag: str, title: str, body: str) -> tuple[bool, str | None]:
        def _clicked(_args: Any) -> None:
            try:
                self._on_open()
            except Exception:  # noqa: BLE001
                pass

        return self._toaster.show_toast(
            tag=tag[:64],
            lines=[title, body],
            on_activated=_clicked,
        )

    def send_test(self) -> tuple[bool, str | None]:
        return self.send(
            tag="life_test",
            title=APP_NAME,
            body="Test notification. Click to open the app.",
        )


def _recent_important_items(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    lookback: timedelta,
    exclude_life: bool,
) -> list[sqlite3.Row]:
    """Active, non-suspicious, non-snoozed items created within `lookback` that are visible to the owner."""
    from secretary.bot import messages
    from secretary.pipeline import life as life_mod
    from secretary.prefs import load_interests
    from secretary.store import repo

    since = repo.utc_iso(now - lookback)
    now_iso = repo.utc_iso(now)
    rows = conn.execute(
        """SELECT * FROM item
           WHERE status = 'active' AND suspicious = 0 AND created_at >= ?
             AND id NOT IN (SELECT item_id FROM item_extra WHERE for_you = 'no')
             AND (snoozed_until IS NULL OR snoozed_until <= ?)
           ORDER BY id DESC""",
        (since, now_iso),
    ).fetchall()
    if exclude_life:
        rows = [r for r in rows if r["life_kind"] not in life_mod.LIFE_KINDS]
    return messages.visible(rows, load_interests(conn))


def dispatch_windows_reminders(
    conn: sqlite3.Connection,
    settings: Any,
    *,
    now: datetime,
    notifier: WindowsReminderNotifier | None = None,
) -> list[str]:
    """Send due life reminders, calendar event reminders, clash warnings, urgent deadlines,
    and new important email updates as Windows notifications.

    Records each delivered item under its own `win:` key in `proactive_sent` so Windows and
    Discord each deliver once and Windows never double-counts the daily limit.
    Returns the list of `win:` keys recorded.
    """
    from secretary.bot import messages
    from secretary.pipeline import life as life_mod
    from secretary.pipeline import proactive
    from secretary.prefs import is_quiet_hours, load_interests, load_proactive_prefs
    from secretary.store import repo

    if repo.is_paused(conn):
        return []
    p_prefs = load_proactive_prefs(conn)
    if not p_prefs.enabled or not p_prefs.win_notify_enabled:
        return []

    win = notifier or WindowsReminderNotifier()
    show_titles = bool(p_prefs.win_notify_show_titles)
    local_now = now.astimezone(settings.tz)
    quiet = is_quiet_hours(local_now.time(), p_prefs)
    raw_sent = repo.proactive_sent_keys(conn)
    win_sent = {k[4:] for k in raw_sent if k.startswith("win:")}
    recorded: list[str] = []

    # 1. Life reminders (morning batch + 2h urgent appointment reminders)
    if not quiet and p_prefs.kind_enabled("life"):
        for rem in life_mod.collect_life_reminders(conn, settings, now=now, channel_prefix="win:"):
            title = rem.win_full_title if show_titles else rem.win_title
            body = rem.win_full_body if show_titles else rem.win_body
            ok, _hint = win.send(tag=rem.key, title=title, body=body)
            if ok:
                for mk in rem.member_keys:
                    wk = f"win:{mk}"
                    proactive.record_sent(conn, key=wk, kind="life", now=now)
                    win_sent.add(mk)
                    recorded.append(wk)

    # 2. Calendar event reminders (30 min before own events; outside quiet hours / daily limit)
    if p_prefs.event_enabled:
        for ev in proactive.event_reminders(conn, settings, now=now, minimal=not show_titles):
            if ev.key in win_sent:
                continue
            title = "Coming up"
            body = ev.plain_text if show_titles else "Something in your calendar is coming up. Open the app to see it."
            ok, _hint = win.send(tag=ev.key, title=title, body=body)
            if ok:
                wk = f"win:{ev.key}"
                proactive.record_sent(conn, key=wk, kind="event", now=now)
                win_sent.add(ev.key)
                recorded.append(wk)

    # 3. Clash warnings (respect quiet hours)
    if not quiet and p_prefs.kind_enabled("clash"):
        clash = proactive.check_clash(conn, settings, now)
        if clash is not None and clash.key not in win_sent:
            title = "Two things at the same time"
            body = clash.plain_text if show_titles else "2 calendar items overlap. Open the app to see them."
            ok, _hint = win.send(tag=clash.key, title=title, body=body)
            if ok:
                wk = f"win:{clash.key}"
                proactive.record_sent(conn, key=wk, kind="clash", now=now)
                win_sent.add(clash.key)
                recorded.append(wk)

    # 4. Urgent 48h deadlines & moved deadlines (respect quiet hours, max 3 per tick)
    if not quiet and p_prefs.kind_enabled("urgent"):
        interests = load_interests(conn)
        urgent_rows = messages.visible(repo.urgent_unalerted(conn, now=now, within=timedelta(hours=48)), interests)
        if p_prefs.kind_enabled("life"):
            urgent_rows = [r for r in urgent_rows if r["life_kind"] not in life_mod.LIFE_KINDS]
        moved_rows = messages.visible(repo.unalerted_moves(conn), interests)
        sent_urgent = 0
        for row in urgent_rows:
            if sent_urgent >= 3:
                break
            item_id = int(row["id"])
            key = f"urgent:{item_id}"
            if key in win_sent:
                continue
            clean = life_mod.strip_sensitive(str(row["title"] or ""), 120)
            course = life_mod.strip_sensitive(str(row["course"] or ""), 30)
            title = "Deadline coming up"
            body = (f"{course}: {clean}" if course else clean) if show_titles else "A deadline is due within 48 hours. Open the app to see it."
            ok, _hint = win.send(tag=key, title=title, body=body)
            if ok:
                wk = f"win:{key}"
                proactive.record_sent(conn, key=wk, kind="urgent", now=now)
                win_sent.add(key)
                recorded.append(wk)
                sent_urgent += 1
        for row in moved_rows:
            if sent_urgent >= 3:
                break
            item_id = int(row["id"])
            key = f"moved:{item_id}"
            if key in win_sent:
                continue
            clean = life_mod.strip_sensitive(str(row["title"] or ""), 120)
            course = life_mod.strip_sensitive(str(row["course"] or ""), 30)
            title = "Deadline moved"
            body = (f"{course}: {clean}" if course else clean) if show_titles else "A deadline moved. Open the app to see it."
            ok, _hint = win.send(tag=key, title=title, body=body)
            if ok:
                wk = f"win:{key}"
                proactive.record_sent(conn, key=wk, kind="urgent", now=now)
                win_sent.add(key)
                recorded.append(wk)
                sent_urgent += 1

    # 5. New important emails / extracted items (respect quiet hours)
    if not quiet and p_prefs.kind_enabled("mail"):
        lookback = max(timedelta(hours=2), timedelta(minutes=int(getattr(settings, "collect_interval_min", 60)) * 2))
        candidates = _recent_important_items(conn, now=now, lookback=lookback, exclude_life=p_prefs.kind_enabled("life"))
        new_items = [
            r for r in candidates
            if f"mail:{int(r['id'])}" not in win_sent
            and f"urgent:{int(r['id'])}" not in win_sent
            and f"moved:{int(r['id'])}" not in win_sent
        ]
        if len(new_items) == 1:
            row = new_items[0]
            item_id = int(row["id"])
            course = life_mod.strip_sensitive(str(row["course"] or ""), 30)
            clean_title = life_mod.strip_sensitive(str(row["title"] or ""), 120)
            title = f"New update ({course})" if (show_titles and course) else "New important email"
            body = (
                clean_title
                if show_titles
                else (f"{course}: new important update. Open the app to see it." if course else "1 new important update. Open the app to see it.")
            )
            ok, _hint = win.send(tag=f"mail:{item_id}", title=title, body=body)
            if ok:
                wk = f"win:mail:{item_id}"
                proactive.record_sent(conn, key=wk, kind="mail", now=now)
                win_sent.add(f"mail:{item_id}")
                recorded.append(wk)
        elif len(new_items) > 1:
            clean_titles = [life_mod.strip_sensitive(str(r["title"] or ""), 80) for r in new_items]
            title = f"{len(new_items)} new important updates"
            body = (
                "; ".join(t for t in clean_titles[:3] if t)
                if show_titles
                else f"{len(new_items)} new important updates. Open the app to see them."
            )
            ok, _hint = win.send(tag=f"mail_batch:{int(now.timestamp())}", title=title, body=body)
            if ok:
                for r in new_items:
                    item_id = int(r["id"])
                    wk = f"win:mail:{item_id}"
                    proactive.record_sent(conn, key=wk, kind="mail", now=now)
                    win_sent.add(f"mail:{item_id}")
                    recorded.append(wk)

    return recorded
