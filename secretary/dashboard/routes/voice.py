"""Hold-to-talk: the settings card, and the line between the listening part and the chat page.

`/ws/voice` hands what was heard to the open page, which sends it through its ordinary chat. The page says back only
how it went. Nothing that was said is logged or stored here.
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from secretary import settings_edit
from secretary.dashboard.parts import DashboardParts
from secretary.safety.cross_site import own_origin
from secretary.store import vault_lock
from secretary.store.db import connect
from secretary.llm import ear as ear_mod
from secretary.voice import buttons, words
from secretary.voice.service import Parts, VoiceService

SUPPORTED = sys.platform == "win32"
_KNOWN = ("Gemini", "Muse", "Spotify", "WhatsApp", "Canvas", "Discord", "Gmail", "Outlook")


class VoicePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    button: str | None = Field(None, max_length=60)
    replies: bool | None = None


def names_to_expect(settings: Any, db_path: Any) -> tuple[str, ...]:
    """Names the listening model spells right when it is told them: the owner's apps, websites and friends."""
    from secretary.collectors.desktop.policy import parse_allowed_apps

    out = list(_KNOWN)
    try:
        out += [a.title() for a in parse_allowed_apps(str(getattr(settings, "desktop_allowed_apps", "") or ""))]
    except ValueError:
        pass
    conn = connect(db_path)
    try:
        for sql in ("SELECT name FROM site ORDER BY id LIMIT 10", "SELECT name FROM friend ORDER BY id LIMIT 15"):
            try:
                out += [str(r[0]) for r in conn.execute(sql)]
            except Exception:  # noqa: BLE001 - names only help; without them it still listens
                continue
    finally:
        conn.close()
    seen: dict[str, str] = {}
    for name in out:
        name = " ".join(name.replace(",", " ").split())[:30]
        if name:
            seen.setdefault(name.casefold(), name)
    return tuple(seen.values())[:35]


class PageLine:
    """The open app window. When there are several, the one opened last gets the words, so nothing is done twice."""

    def __init__(self) -> None:
        self._pages: list[tuple[WebSocket, asyncio.AbstractEventLoop]] = []

    @property
    def open(self) -> bool:
        return bool(self._pages)

    def add(self, ws: WebSocket) -> None:
        self._pages.append((ws, asyncio.get_running_loop()))

    def remove(self, ws: WebSocket) -> None:
        self._pages = [p for p in self._pages if p[0] is not ws]

    def send(self, kind: str, text: str) -> bool:
        for ws, loop in reversed(self._pages):
            try:
                asyncio.run_coroutine_threadsafe(ws.send_text(json.dumps({"type": kind, "text": text})), loop).result(3)
                return True
            except Exception:  # noqa: BLE001 - that window has just closed
                self.remove(ws)
        return False


def register(app: FastAPI, parts: DashboardParts) -> None:
    settings, db_path, data_dir = parts.settings, parts.db_path, parts.data_dir
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    line = PageLine()

    def make() -> Parts:
        from secretary.voice.windows import make_parts

        return make_parts(ear_mod.Ear(settings))

    service = VoiceService(settings, parts=make, deliver=line.send, connected=lambda: line.open,
                           locked=lambda: vault_lock.is_campus_locked(data_dir), ready=lambda: ear_mod.files(settings) is not None,
                           names=lambda: names_to_expect(settings, db_path))
    app.state.voice = service
    app.state.voice_line = line

    def state() -> dict[str, Any]:
        return {"supported": SUPPORTED, "installed": ear_mod.files(settings) is not None, "enabled": service.enabled,
                "button": service.button, "button_name": buttons.name_of(service.button), "tap": buttons.can_claim(service.keys) and not service.taken,
                "caution": buttons.caution(service.button, taken=service.taken),
                "replies": bool(getattr(settings, "voice_replies", False))}

    @app.get("/api/voice")
    def api_voice() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return state()

    @app.post("/api/voice", dependencies=[Depends(guard_mutation)])
    def api_voice_set(body: VoicePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        wanted = {"voice_enabled": body.enabled, "voice_button": body.button, "voice_replies": body.replies}
        conn = connect(db_path)
        try:
            for key, value in wanted.items():
                if value is None or value == getattr(settings, key):
                    continue
                planned = settings_edit.plan_change(conn, settings, key, str(value))
                settings_edit.apply_change(conn, settings, planned.arguments(), now=parts._now())
            settings_edit.apply_overrides(settings, conn)  # also right after the very first start
        except settings_edit.SettingEditError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            conn.close()
        return {"ok": True, **state()}

    @app.post("/api/voice/key", dependencies=[Depends(guard_mutation)])
    def api_voice_key() -> dict[str, Any]:
        """The owner presses the key they want; it is saved when it can be held and does no harm."""
        _no_my_data_in_sandbox()
        try:
            word = service.choose()
        except buttons.ButtonError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        if not word:
            raise HTTPException(status_code=409, detail="No key came through, so nothing changed. Some buttons on a microphone "
                                "only switch its sound and tell Windows nothing; then choose a key on the keyboard or mouse.")
        return api_voice_set(VoicePayload(button=word))

    @app.websocket("/ws/voice")
    async def ws_voice(ws: WebSocket) -> None:
        # stricter than the other feeds: only this app's own window may hear what the owner said
        origin = ws.headers.get("origin")
        if sandbox_public or not origin or not own_origin(origin, ws.headers.get("host", ""), allow_tauri=True):
            await ws.close(code=1008)
            return
        await ws.accept()
        line.add(ws)
        try:
            while True:
                try:
                    got = json.loads(await ws.receive_text())
                except ValueError:
                    continue
                if isinstance(got, dict):
                    service.report(str(got.get("outcome") or ""), str(got.get("reply") or ""),
                                   zh=words.is_chinese(str(got.get("heard") or "")) if got.get("heard") else None)
        except Exception:  # noqa: BLE001 - the window closed
            pass
        finally:
            line.remove(ws)
