"""The one AI switch in Settings, talking to it, and the line between the listening part and the app page.

`/ws/voice` hands what was heard to the open page, which runs it as a quiet job (17g_voice.js) with the same rules as the
chat. The page says back how it went, or which one step needs a yes. Nothing that was said is logged or stored here.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from secretary import settings_edit
from secretary.agent_loop.runner import _is_question
from secretary.dashboard.parts import DashboardParts
from secretary.pipeline import health_words
from secretary.pipeline.health import is_health_question
from secretary.safety.cross_site import own_origin
from secretary.store import repo, vault_lock
from secretary.store.db import connect
from secretary.llm import ear as ear_mod
from secretary.llm import on_demand, server as model_server
from secretary.voice import buttons, consent, words
from secretary.voice.service import Parts, Report, VoiceService

SUPPORTED = sys.platform == "win32"
TALK_AGAIN = "talk_again"  # talking was on when the AI was turned off, so turning it on brings talking back
_KNOWN = ("hi", "see you", "Gemini", "Muse", "Spotify", "WhatsApp", "Canvas", "Discord", "Gmail", "Outlook")


class VoicePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ai: bool | None = None  # the one switch: the AI and everything that needs it
    enabled: bool | None = None
    button: str | None = Field(None, max_length=60)
    replies: bool | None = None
    cursor: bool | None = None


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


def _about_health(heard: str) -> bool:
    return bool(heard) and (is_health_question(heard) or health_words.parse(heard) is not None)


def remember_place() -> None:
    """Where the owner has just clicked, for "write here" (collectors/desktop/clicked.py). Read before anything is drawn."""
    try:
        from secretary.collectors.desktop import clicked
    except ImportError:
        return
    clicked.remember()


class PageLine:
    """The open app window. When there are several, the one opened last gets the words, so nothing is done twice."""

    def __init__(self) -> None:
        self._pages: list[tuple[WebSocket, asyncio.AbstractEventLoop]] = []

    @property
    def open(self) -> bool:
        return bool(self._pages)

    def add(self, ws: WebSocket) -> None:
        self._pages.append((ws, asyncio.get_running_loop()))

    def front(self, ws: WebSocket) -> None:
        """This window is the one the owner is using now."""
        self._pages.sort(key=lambda p: p[0] is ws)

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

        return make_parts(
            ear_mod.Ear(settings),
            data_dir / "bubble-place.json",
            tts_url=str(getattr(settings, "voice_tts_url", "") or ""),
            tts_model=str(getattr(settings, "voice_tts_model", "") or ""),
        )

    def read_yes(text: str) -> str:
        return consent.read(text, getattr(parts.chat_service, "llm", None))

    def wake() -> None:
        threading.Thread(target=on_demand.wake_for_chat, args=(settings,), name="voice-wake", daemon=True).start()

    service = VoiceService(settings, parts=make, deliver=line.send, connected=lambda: line.open,
                           locked=lambda: vault_lock.is_campus_locked(data_dir), ready=lambda: ear_mod.files(settings) is not None,
                           names=lambda: names_to_expect(settings, db_path), wake=wake, read_yes=read_yes,
                           pressed=remember_place)
    app.state.voice = service

    def start() -> None:
        """Talking was turned on before it was one switch with app control: the owner's apps join it once."""
        if vault_lock.is_campus_locked(data_dir):  # nothing can be read before the PIN: the next unlocked start does it
            service.start()
            return
        conn = connect(db_path)
        try:
            row = conn.execute("SELECT 1 FROM setting WHERE key = ?", (settings_edit.OVERRIDE_PREFIX + "desktop_control_enabled",))
            if service.enabled and not settings.desktop_control_enabled and row.fetchone() is None:
                planned = settings_edit.plan_change(conn, settings, "desktop_control_enabled", "True")
                settings_edit.apply_change(conn, settings, planned.arguments(), now=parts._now())
        except settings_edit.SettingEditError:
            pass
        finally:
            conn.close()
        service.start()

    app.state.voice_start = start
    app.state.voice_line = line

    def state() -> dict[str, Any]:
        return {"supported": SUPPORTED, "installed": ear_mod.files(settings) is not None, "enabled": service.enabled,
                "button": service.button, "button_name": buttons.name_of(service.button), "tap": buttons.can_claim(service.keys) and not service.taken,
                "caution": buttons.caution(service.button, taken=service.taken),
                "replies": bool(getattr(settings, "voice_replies", False)),
                "cursor": bool(getattr(settings, "use_owner_cursor", False))}

    @app.get("/api/voice")
    def api_voice() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return state()

    @app.post("/api/voice", dependencies=[Depends(guard_mutation)])
    def api_voice_set(body: VoicePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        talk_too = body.enabled
        if body.ai is not None:  # off takes talking with it; on brings it back only when it was on before
            conn = connect(db_path)
            try:
                if not body.ai:
                    if service.enabled:
                        repo.set_setting(conn, TALK_AGAIN, "1")
                    talk_too = False if service.enabled else None
                elif repo.get_setting(conn, TALK_AGAIN) == "1":
                    talk_too = True
                    repo.set_setting(conn, TALK_AGAIN, "")
                conn.commit()
            finally:
                conn.close()
        wanted = {"voice_enabled": talk_too, "voice_button": body.button, "voice_replies": body.replies,
                  "use_owner_cursor": body.cursor}
        conn = connect(db_path)
        try:
            for key, value in wanted.items():
                if value is None or value == getattr(settings, key):
                    continue
                planned = settings_edit.plan_change(conn, settings, key, str(value))
                settings_edit.apply_change(conn, settings, planned.arguments(), now=parts._now())
            settings_edit.apply_overrides(settings, conn)
            if talk_too and not getattr(settings, "desktop_control_enabled", False):  # the switch was on already
                planned = settings_edit.plan_change(conn, settings, "desktop_control_enabled", "True")
                settings_edit.apply_change(conn, settings, planned.arguments(), now=parts._now())
            settings_edit.apply_overrides(settings, conn)  # also right after the very first start
        except settings_edit.SettingEditError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            conn.close()
        turn = body.ai if body.ai is not None else body.enabled
        message = _ai(turn) if turn is not None else ""
        return {"ok": True, "message": message, **state()}

    def _ai(on: bool) -> str:
        """The one switch also starts or stops the AI itself."""
        on_demand.set_owner_off(settings, not on)
        if not on:
            if not on_demand.stop(settings):
                model_server.stop(settings)  # one started by hand is left alone
            return "Turned off."
        if model_server.missing(settings, experts=False) or model_server.status(settings)["up"]:
            return "Turned on."
        if on_demand.available(settings):
            return "Turning on. This can take a minute." if on_demand.start(settings) else (
                "Turned on, but the AI could not start just now. It tries again when you ask something.")
        code, text = model_server.start(settings, experts=False)
        return text if code else "Turning on. This can take a minute."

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

    def talk(kind: str, got: dict[str, Any], heard: str) -> None:
        """The microphone button and the live call in the chat (voice/in_chat.py)."""
        if kind == "answer":
            outcome = str(got.get("outcome") or "")
            service.chat.order("answer", Report(
                outcome if outcome in words.OUTCOMES else "finished", str(got.get("reply") or "")[:6000],
                words.is_chinese(heard) if heard else service.zh, str(got.get("step") or "")[:200],
                private=got.get("private") is True or _about_health(heard)))
        elif kind in ("once", "call", "done", "end", "hush"):
            service.chat.order(kind)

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
                    heard = str(got.get("heard") or "")
                    if "talk" in got:
                        line.front(ws)
                        talk(str(got["talk"]), got, heard)
                        continue
                    service.report(str(got.get("outcome") or ""), str(got.get("reply") or ""), step=str(got.get("step") or "")[:200],
                                   zh=words.is_chinese(heard) if heard else None, private=got.get("private") is True or _about_health(heard),
                                   silent=got.get("did") is True and not _is_question(heard))
        except Exception:  # noqa: BLE001 - the window closed
            pass
        finally:
            line.remove(ws)
