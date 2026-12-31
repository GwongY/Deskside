"""Settings: AI model, first start, mail account, Discord bot and background work."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException

from secretary import settings_edit, user_kind
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import AboutYouPayload, AiSetupPayload, LookPayload, MailAccountPayload, ModelStartPayload, SecretPayload
from secretary.dashboard.setup_status import FIRST_START_KEY, first_start
from secretary.llm.client import server_status
from secretary.safety import egress
from secretary.store import repo
from secretary.store.db import connect

# Google's own page where an app password is made; the Mail account guide links to it (opened in a normal browser tab).
GMAIL_APP_PASSWORD_URL = "https://myaccount.google.com/apppasswords"


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    @app.get("/api/experts")
    def api_experts() -> dict[str, Any]:
        """The campus experts (LoRA) routing in use: which step goes to which adapter, or off."""
        val = str(getattr(settings, "llm_lora_by_step", "") or "").strip()
        return {"value": val if val and val.lower() not in ("off", "none") else "off"}

    _SHOWN_SETTINGS = ("email_send_mode", "email_send_max_per_day", "outlook_send_account", "notes_dir",
                       "llama_server_bin", "llm_model_file", "llm_lora_files", "llm_lora_by_step", "llm_model",
                       "vision_model_file", "vision_mmproj_file", "ocr_base_url", "llm_planner_model",
                       "llm_planner_base_url", "llm_planner_thinking", "chrome_path", "whisper_model_dir", "polyu_sso_auto")

    @app.put("/api/look", dependencies=[Depends(guard_mutation)])
    def api_look(body: LookPayload) -> dict[str, Any]:
        """The look: dark, white or a colour, the moving water, and how wide the middle is. The chat can change the same settings."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            settings_edit.apply_overrides(settings, conn)  # another window or the chat may have changed it
            for key, value in (("page_width", body.width), ("theme", body.theme), ("water", body.water)):
                if value is None or value == getattr(settings, key):
                    continue
                planned = settings_edit.plan_change(conn, settings, key, str(value))
                settings_edit.apply_change(conn, settings, planned.arguments(), now=_now())
            settings_edit.apply_overrides(settings, conn)
        except settings_edit.SettingEditError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            conn.close()
        return {"ok": True, "width": settings.page_width, "theme": settings.theme, "water": settings.water}

    @app.get("/api/setting-values")
    def api_setting_values() -> dict[str, Any]:
        """The current value of the settings the Settings page offers buttons for (changed only by an Ask card)."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            out = {}
            for key in _SHOWN_SETTINGS:
                spec = settings_edit._BY_KEY.get(key)
                if spec is None:
                    continue
                val = settings_edit.current_value(conn, settings, spec)
                shown = spec.show(None if val in ("off", None) and spec.kind in ("folder", "llama_exe", "gguf",
                                                                                "gguf_list", "model_off", "local_url_off") else val)
                out[key] = {"label": spec.label, "value": shown,
                            "raw": "" if val is None else str(val), "restart": spec.restart}
            return {"settings": out}
        finally:
            conn.close()

    # ---- the local model server (Settings -> Model): status, Start (base or with experts), Stop ----
    def _llm_seen(st: dict[str, Any]) -> dict[str, Any]:
        llm_obj = getattr(chat_service, "llm", None)
        if st.get("up") and hasattr(llm_obj, "mark_online"):
            llm_obj.mark_online()  # a server that is back answers the next chat at once
        return st

    @app.get("/api/model-server")
    def api_model_server() -> dict[str, Any]:
        from secretary.llm import server as model_server

        st = _llm_seen(model_server.status(settings))
        st["on_demand"] = False
        if sandbox_public:
            st.update(can_start_base=False, can_start_experts=False, log=None)
            return st
        from secretary.llm import on_demand

        st["turned_off"] = on_demand.turned_off(settings)
        if on_demand.available(settings):
            st.update(on_demand=True, can_start_base=True, idle_minutes=settings.ai_idle_minutes)
            if not st["started_here"] and on_demand.running_here(settings):
                st["started_here"] = True
                if not st["up"]:
                    st.update(loading=True, message="The model server is starting and loading the model. This can "
                                                    "take a minute.")
        return st

    @app.post("/api/model-server/start", dependencies=[Depends(guard_mutation)])
    async def api_model_server_start(body: ModelStartPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        from secretary.llm import on_demand

        on_demand.set_owner_off(settings, False)
        if on_demand.available(settings) and not model_server.missing(settings, experts=body.experts):
            # noted like a load by the desktop shortcut or a background read, so it unloads when idle
            if await asyncio.to_thread(on_demand.start, settings, experts=body.experts):
                return {"ok": True, "message": "Turning on. This can take a minute."}
            raise HTTPException(status_code=409, detail="The AI could not be started. Restart the PC and try again.")
        code, msg = await asyncio.to_thread(model_server.start, settings, experts=body.experts)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    from secretary.llm import setup_ai

    ai_setup = setup_ai.AiSetup(settings, save=setup_ai.save_paths(db_path, settings))
    app.state.ai_setup = ai_setup

    @app.get("/api/ai-setup")
    def api_ai_setup(what: Literal["main", "vision", "speed", "voice"] = "main") -> dict[str, Any]:
        """What the one-button AI setup would download, or how far it is. No file paths."""
        _no_my_data_in_sandbox()
        st = ai_setup.status(what)
        up = False
        if not st.get("installed"):
            url = settings.llm_base_url if what == "main" else settings.vision_base_url
            try:
                up = bool(server_status(url, timeout_s=0.4).get("up"))
            except Exception:  # noqa: BLE001 - treat probe errors as offline
                up = False
        st["server_up"] = up
        return st

    @app.post("/api/ai-setup/start", dependencies=[Depends(guard_mutation)])
    def api_ai_setup_start(body: AiSetupPayload) -> dict[str, Any]:
        """The owner pressed the button: download the pinned files, check them, save the settings, start the AI."""
        _no_my_data_in_sandbox()
        try:
            ai_setup.start(body.what)
        except setup_ai.SetupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return {"ok": True, **ai_setup.status(body.what)}

    @app.post("/api/ai-setup/pause", dependencies=[Depends(guard_mutation)])
    def api_ai_setup_pause() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        ai_setup.pause()
        return {"ok": True, "message": "Paused. What is downloaded is kept."}

    @app.get("/api/first-start")
    def api_first_start() -> dict[str, Any]:
        if sandbox_public:
            return {"show": False, "connected": True}
        conn = connect(db_path)
        try:
            return first_start(settings, conn)
        finally:
            conn.close()

    @app.post("/api/first-start/done", dependencies=[Depends(guard_mutation)])
    def api_first_start_done() -> dict[str, Any]:
        """The guide was closed or finished: it does not open by itself again."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            repo.set_setting(conn, FIRST_START_KEY, "1")
            conn.commit()
        finally:
            conn.close()
        return {"ok": True}

    @app.get("/api/about-you")
    def api_about_you() -> dict[str, Any]:
        """Who the owner said he is (secretary/user_kind.py); None until he is asked. The sandbox shows the student app."""
        if sandbox_public:
            return {"user_kind": "student", "show_study_tools": True}
        conn = connect(db_path)
        try:
            return {"user_kind": user_kind.stored(conn), "show_study_tools": user_kind.show_study_tools(conn)}
        finally:
            conn.close()

    @app.post("/api/about-you", dependencies=[Depends(guard_mutation)])
    def api_about_you_set(body: AboutYouPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if body.user_kind is None and body.show_study_tools is None:
            raise HTTPException(status_code=422, detail="Provide user_kind or show_study_tools.")
        conn = connect(db_path)
        try:
            message = ""
            if body.user_kind is not None:
                message = user_kind.set_kind(conn, body.user_kind, now=_now())
            if body.show_study_tools is not None:
                message = user_kind.set_study_tools(conn, body.show_study_tools, now=_now())
            return {
                "ok": True,
                "user_kind": user_kind.stored(conn),
                "show_study_tools": user_kind.show_study_tools(conn),
                "message": message,
            }
        finally:
            conn.close()

    @app.get("/api/discord-bot")
    def api_discord_bot() -> dict[str, Any]:
        from secretary.bot import process as bot_process

        from secretary import secret_store

        st = bot_process.status(settings)
        st["token"] = secret_store.describe(settings, "discord_bot_token")
        st["autostart"] = None if sandbox_public else bot_process.autostart_on()
        if sandbox_public:
            st.update(can_start=False, log=None)
        return st

    def _mail_account() -> dict[str, Any]:
        from secretary import secret_store

        pw = secret_store.describe(settings, "gmail_app_password")
        return {"address": settings.gmail_address.strip(), "configured": bool(settings.gmail_configured),
                "password": pw, "saved_here": secret_store.describe(settings, "gmail_address")["source"] == "app",
                "more": secret_store.more_account_addresses(settings),
                "max_more": secret_store.MAX_MORE_ACCOUNTS, "guide_url": GMAIL_APP_PASSWORD_URL}

    @app.get("/api/mail-account")
    def api_mail_account() -> dict[str, Any]:
        """The Gmail that PolyU Outlook forwards to: its address and whether an app password is saved (never the
        password or any part of it)."""
        if sandbox_public:
            return {"address": "", "configured": False, "password": {"set": False}, "saved_here": False,
                    "guide_url": GMAIL_APP_PASSWORD_URL}
        return _mail_account()

    @app.post("/api/mail-account/test", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_test(body: MailAccountPayload) -> dict[str, Any]:
        """Sign in to Gmail read-only with what is typed (or what is saved), open All Mail, sign out."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.collectors import gmail
        from secretary.safety import egress

        try:
            address = secret_store.check("gmail_address", body.address) if (body.address or "").strip() \
                else settings.gmail_address.strip()
            password = secret_store.check("gmail_app_password", body.app_password) \
                if (body.app_password or "").strip() else settings.gmail_app_password
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not address or not password:
            raise HTTPException(status_code=400, detail="Type the Gmail address and the app password first.")
        trial = settings.model_copy(update={"gmail_address": address, "gmail_app_password": password})
        egress.refresh_accounts(trial)  # this one sign-in to Gmail is expected
        try:
            ok, msg = await asyncio.to_thread(gmail.test_login, address, password)
        finally:
            egress.refresh_accounts(settings)
        return {"ok": ok, "message": msg}

    @app.post("/api/mail-account/more", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_more(body: MailAccountPayload) -> dict[str, Any]:
        """Add (or remove) another Gmail to read. Confirmed on the page first; sealed like the first one."""
        _no_my_data_in_sandbox()
        from secretary import secret_store

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.remove:
                gone = secret_store.remove_more_account(settings, body.address or "", now=_now())
                msg = "Removed that mail account." if gone else "That mail account was not in the list."
            else:
                secret_store.add_more_account(settings, body.address or "", body.app_password or "", now=_now())
                msg = "Added. The next collect reads this Gmail too."
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "more_mail_account", "cleared": bool(body.remove)},
                       now=_now())
        finally:
            conn.close()
        if parts.codes_watcher is not None:
            await asyncio.to_thread(parts.codes_watcher.sync_accounts)
        return {"ok": True, "message": msg, **_mail_account()}

    @app.post("/api/mail-account", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_save(body: MailAccountPayload) -> dict[str, Any]:
        """Save (or remove) the Gmail account pasted in Settings. Confirmed on the page first; sealed with Windows;
        the app password is never sent back, logged or audited."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.safety import egress

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.remove:
                secret_store.clear(settings, "gmail_app_password")
                secret_store.clear(settings, "gmail_address")
                msg = "Removed the saved mail account. Mail is not collected until you add one again."
                if settings.gmail_configured:
                    msg = "Removed the saved mail account. The one in .env is used now."
            else:
                values = {"gmail_address": body.address or ""}
                if (body.app_password or "").strip() or not settings.gmail_app_password:
                    values["gmail_app_password"] = body.app_password or ""
                secret_store.save_many(settings, values, now=_now())
                sealed = secret_store.describe(settings, "gmail_app_password")["protection"] == "windows"
                msg = ("Saved. The app password is sealed with Windows so only your account on this PC can read it."
                       if sealed else "Saved in a file only your account can read (Windows sealing is not available "
                       "here).") + " The next collect reads your mail."
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        egress.refresh_accounts(settings)
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "mail_account", "cleared": bool(body.remove)},
                       now=_now())
        finally:
            conn.close()
        if parts.codes_watcher is not None:
            await asyncio.to_thread(parts.codes_watcher.sync_accounts)
        return {"ok": True, "message": msg, **_mail_account()}

    @app.post("/api/discord-bot/token", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_token(body: SecretPayload) -> dict[str, Any]:
        """Save or clear the bot token pasted in Settings. The page asks the owner to confirm first; the value is
        never sent back, logged or written to the audit, only "set" and where it is kept."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.bot import process as bot_process

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.clear:
                info = secret_store.clear(settings, "discord_bot_token")
                msg = "Removed the saved bot token." + (" The token in .env is used now." if info["set"] else "")
            else:
                info = secret_store.save(settings, "discord_bot_token", body.value or "", now=_now())
                msg = ("Saved. It is sealed with Windows so only your account on this PC can read it."
                       if info["protection"] == "windows" else
                       "Saved in a file only your account can read (Windows sealing is not available here).")
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "discord_bot_token", "cleared": bool(body.clear)},
                       now=_now())
        finally:
            conn.close()
        from secretary.safety import egress

        egress.refresh_accounts(settings)
        if bot_process.status(settings)["running"]:
            msg += " Stop and start the bot to use it."
        return {"ok": True, "message": msg, "token": info}

    @app.post("/api/background", dependencies=[Depends(guard_mutation)])
    async def api_background(body: dict[str, Any]) -> dict[str, Any]:
        """The background switch: on = start now and at every Windows sign-in; off = stop now and stay off."""
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(status_code=400, detail="Send on: true or false.")
        code, msg = await asyncio.to_thread(bot_process.set_autostart, on)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        running = (await asyncio.to_thread(bot_process.status, settings))["running"]
        if on and not running:
            _code, more = await asyncio.to_thread(bot_process.start, settings)
            msg += " " + more
        elif not on and running:
            _code, more = await asyncio.to_thread(bot_process.stop, settings)
            msg += " " + more
        return {"ok": True, "on": on, "message": msg}

    @app.post("/api/discord-bot/start", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_start() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        code, msg = await asyncio.to_thread(bot_process.start, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/discord-bot/stop", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_stop() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        code, msg = await asyncio.to_thread(bot_process.stop, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/model-server/restart", dependencies=[Depends(guard_mutation)])
    async def api_model_server_restart() -> dict[str, Any]:
        """Restart after a crash: stop what is left of the server started here, start it again the same way."""
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        code, msg = await asyncio.to_thread(model_server.restart, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        llm_obj = getattr(chat_service, "llm", None)
        if hasattr(llm_obj, "mark_online"):
            llm_obj.mark_online()
        return {"ok": True, "message": msg}

    @app.post("/api/model-server/stop", dependencies=[Depends(guard_mutation)])
    async def api_model_server_stop() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        from secretary.llm import on_demand

        on_demand.set_owner_off(settings, True)
        if await asyncio.to_thread(on_demand.stop, settings):
            return {"ok": True, "message": "Turned off. Chat will not load it again until you turn it on."}
        code, msg = await asyncio.to_thread(model_server.stop, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    # ---- the sign-in card in Ask: bring the sign-in page up in Agent Chrome (the owner signs in by hand) ----
    @app.post("/api/signin/{sid}/open", dependencies=[Depends(guard_mutation)])
    async def api_signin_open(sid: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not re.fullmatch(r"[0-9a-f]{12}", sid or ""):
            raise HTTPException(status_code=404, detail="No such sign-in card.")
        res = await asyncio.to_thread(chat_service.open_signin, sid)
        if not res.get("ok"):
            raise HTTPException(status_code=409, detail=str(res.get("message") or "Not done."))
        return res

    # ---- app updates from GitHub Releases ----
    from secretary.app_update import AppUpdater, UpdateError

    updater = AppUpdater(settings)
    app.state.app_updater = updater

    @app.get("/api/app-update")
    def api_app_update() -> dict[str, Any]:
        return updater.status()

    @app.post("/api/app-update/check", dependencies=[Depends(guard_mutation)])
    async def api_app_update_check() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            return await asyncio.to_thread(updater.check)
        except UpdateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/app-update/download", dependencies=[Depends(guard_mutation)])
    async def api_app_update_download() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            return updater.start_download()
        except UpdateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/app-update/install", dependencies=[Depends(guard_mutation)])
    async def api_app_update_install() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            return await asyncio.to_thread(updater.open_installer)
        except UpdateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    # ---- local Desktop Google OAuth (gmail.readonly, PKCE, DPAPI-sealed refresh token) ----
    from secretary.collectors import gmail_oauth

    @app.get("/api/mail-account/google-oauth")
    def api_gmail_oauth_status() -> dict[str, Any]:
        if sandbox_public:
            return {"connected": False, "address": "", "client_configured": False, "client_id": "", "protection": "none"}
        return gmail_oauth.status(settings)

    @app.post("/api/mail-account/google-oauth/config", dependencies=[Depends(guard_mutation)])
    def api_gmail_oauth_config(body: dict[str, Any]) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = gmail_oauth.save_client_config(
                settings,
                str(body.get("client_id") or ""),
                str(body.get("client_secret") or ""),
            )
            egress.refresh_accounts(settings)
            conn = connect(db_path)
            try:
                repo.audit(conn, "owner", "gmail_oauth_config", {"configured": True}, now=_now())
                conn.commit()
            finally:
                conn.close()
            return {"ok": True, **st}
        except gmail_oauth.GmailOAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/mail-account/google-oauth/start", dependencies=[Depends(guard_mutation)])
    def api_gmail_oauth_start(body: dict[str, Any] | None = None) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        open_browser = True if body is None else bool(body.get("open_browser", True))
        try:
            egress.refresh_accounts(settings)
            res = gmail_oauth.start_oauth_flow(settings, open_browser=open_browser)
            conn = connect(db_path)
            try:
                repo.audit(conn, "owner", "gmail_oauth_started", {}, now=_now())
                conn.commit()
            finally:
                conn.close()
            return res
        except gmail_oauth.GmailOAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/mail-account/google-oauth/disconnect", dependencies=[Depends(guard_mutation)])
    def api_gmail_oauth_disconnect(body: dict[str, Any] | None = None) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        addr = str((body or {}).get("address") or "").strip()
        st = gmail_oauth.disconnect(settings, address=addr, keep_client=True)
        egress.refresh_accounts(settings)
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "gmail_oauth_disconnected", {"single": bool(addr)}, now=_now())
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "message": "Disconnected.", **st}
