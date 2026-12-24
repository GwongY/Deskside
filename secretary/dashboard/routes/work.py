"""Agent Chrome, saved portal pages, collect, transcripts and the Discord detail level."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from secretary import privacy_report
from secretary.bot import commands, messages
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import ConfirmPayload, DiscordDetailPayload, OpenSitePayload
from secretary.llm.client import server_status
from secretary.store import repo
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _no_privacy_in_sandbox = parts._no_privacy_in_sandbox
    _now = parts._now
    collect_state = parts.collect_state
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_mutation = parts.guard_mutation
    llm = parts.llm
    settings = parts.settings

    # ---- the Agent Chrome (Settings -> Agent Chrome): status, Start, Close and restart, sign-in per site ----
    def _tcp_up(host: str, port: int) -> bool:
        import socket

        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            return False

    @app.get("/api/agent-chrome")
    async def api_agent_chrome() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import chrome_launcher
        from secretary.collectors import cdp

        st = await asyncio.to_thread(chrome_launcher.status, settings, tcp_probe=_tcp_up)
        conn = connect(db_path)
        try:
            sites = repo.list_sites(conn)
        finally:
            conn.close()
        tabs: list[dict[str, str]] = []
        if st["running"]:
            hosts = [h for x in sites if x.enabled for h in (*x.allowed_hosts, *x.signin_hosts)]
            try:  # each matching tab's page is read (never clicked) to tell a sign-in page from a signed-in one
                tabs = await asyncio.to_thread(cdp.tabs_with_pages, settings.chrome_cdp_url, hosts)
            except Exception:  # noqa: BLE001 - fall back to addresses and titles only
                try:
                    tabs = cdp.open_tabs(settings.chrome_cdp_url)
                except cdp.CDPConnectionError:
                    tabs = []
        st["tabs"] = len(tabs)
        st["sites"] = cdp.site_signin_states(sites, tabs)
        return st

    @app.post("/api/agent-chrome/start", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_start() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import chrome_launcher

        code, msg = await asyncio.to_thread(chrome_launcher.launch, settings, tcp_probe=_tcp_up)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/agent-chrome/restart", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_restart(body: ConfirmPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm first: this closes every Agent Chrome window.")
        from secretary import chrome_launcher

        code, msg = await asyncio.to_thread(chrome_launcher.restart, settings, tcp_probe=_tcp_up)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/agent-chrome/open-site", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_open_site(body: OpenSitePayload) -> dict[str, Any]:
        """Open one of your sites' start page in Agent Chrome so you can sign in there yourself."""
        _no_my_data_in_sandbox()
        from secretary.collectors import cdp

        conn = connect(db_path)
        try:
            site = next((x for x in repo.list_sites(conn) if x.name == body.name and x.enabled), None)
        finally:
            conn.close()
        if site is None:
            raise HTTPException(status_code=404, detail="No such site.")
        try:
            await asyncio.to_thread(cdp.open_new_tab, settings.chrome_cdp_url, site.start_url)
        except cdp.CDPConnectionError:
            raise HTTPException(status_code=409, detail="Agent Chrome is not open. Press Start first.") from None
        return {"ok": True, "message": f"Opened {site.name} in Agent Chrome. Sign in there yourself; "
                                       "I never type passwords."}

    @app.get("/api/portal-pages")
    def api_portal_pages() -> dict[str, Any]:
        """Test copies of portal pages saved on this PC (data/portal_pages, git-ignored) and their checks."""
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        pages = []
        for d in fixtures.saved_pages():
            try:
                rep = fixtures.check_capture(d)
            except Exception as exc:  # noqa: BLE001 - a damaged folder is listed, not fatal
                pages.append({"name": d.name, "problems": [f"could not read it ({type(exc).__name__})"]})
                continue
            pages.append({"name": rep["name"], "url": rep["url"], "controls": len(rep["controls"]),
                          "reads": sorted(rep["extracted"]), "problems": rep["problems"]})
        return {"pages": pages}

    @app.post("/api/portal-pages/capture", dependencies=[Depends(guard_mutation)])
    async def api_portal_pages_capture(body: dict[str, Any]) -> dict[str, Any]:
        """Save a redacted copy of the Agent Chrome tab that is on one of your sites. Read only."""
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        try:
            out = await asyncio.to_thread(
                fixtures.capture_open_tab, settings, name=str(body.get("name") or ""),
                redact=str(body.get("redact") or ""), scramble_numbers=body.get("scramble") is True)
        except fixtures.CaptureError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        rep = out["report"]
        return {"ok": True, "name": out["name"], "url": out["meta"]["url"], "redactions": out["meta"]["redactions"],
                "controls": len(rep["controls"]), "reads": sorted(rep["extracted"]), "problems": rep["problems"],
                "message": f"Saved {out['meta']['url']} as {out['name']}."}

    @app.delete("/api/portal-pages/{name}", dependencies=[Depends(guard_action)])
    def api_portal_pages_delete(name: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        try:
            gone = fixtures.delete_capture(name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not gone:
            raise HTTPException(status_code=404, detail="No saved page with that name.")
        return {"ok": True}

    def _collect_message(stats: dict[str, Any]) -> str:
        parts = [f"Read {int(stats.get('pages', 0))} messages and pages ({int(stats.get('new', 0))} new); "
                 f"found {int(stats.get('items', 0))} deadlines and events."]
        if stats.get("needs_login"):
            names = stats.get("site_names") or {}
            parts.append("Sign in needed: " + ", ".join(str(names.get(x, x)) for x in stats["needs_login"])[:200] +
                         " (Settings -> Agent Chrome).")
        if stats.get("chrome_closed"):
            parts.append("Agent Chrome was closed, so your sites were skipped (Settings -> Agent Chrome).")
        if int(stats.get("waiting", 0)):
            parts.append(f"{int(stats['waiting'])} waiting: they are read the next time the AI is on.")
        if int(stats.get("errors", 0)):
            parts.append(f"{int(stats['errors'])} could not be read.")
        return " ".join(parts)

    @app.post("/api/collect", dependencies=[Depends(guard_mutation)])
    async def api_collect() -> dict[str, Any]:
        """Collect now: read new mail (read-only) and your sites, the same run the bot does on its timer."""
        _no_my_data_in_sandbox()
        if collect_state["running"]:
            return {"ok": True, "running": True, "message": "Already collecting. This page updates when it is done."}
        model = llm
        if model is None:
            from secretary.llm.factory import make_llm

            model = make_llm(settings)
        collect_state.update(running=True, message="Collecting…")

        def work() -> None:
            from secretary.llm import on_demand
            from secretary.pipeline.collect import collect_all, read_waiting

            try:
                down = on_demand.available(settings) and not server_status(settings.llm_base_url).get("up")
                stats = collect_all(settings, model, now=_now(), live=True, **({"defer_ai": True} if down else {})) or {}
                if down and stats.get("waiting"):
                    collect_state["message"] = (f"{int(stats['waiting'])} waiting to be read. Loading the AI first, "
                                                "which can take about 4 minutes…")
                    if on_demand.wake_for_chat(settings) and on_demand.wait_ready(settings):
                        if hasattr(model, "mark_online"):
                            model.mark_online()
                        read = read_waiting(settings, model, now=_now()) or {}
                        stats.update({k: v for k, v in read.items() if k not in ("pages", "new")}, waiting=0)
                collect_state["message"] = _collect_message(stats)
            except Exception as exc:  # noqa: BLE001 - type only: a message may hold private text
                collect_state["message"] = f"Collect stopped ({type(exc).__name__}). Check Settings -> Model and Mail account."
            finally:
                collect_state.update(running=False, finished=_now().isoformat(timespec="seconds"))

        asyncio.get_running_loop().run_in_executor(None, work)
        return {"ok": True, "running": True, "message": "Collecting new mail and your sites. This can take a minute."}

    @app.get("/api/collect")
    def api_collect_status() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return {"running": bool(collect_state["running"]), "message": str(collect_state["message"]),
                "finished": collect_state["finished"]}

    transcribe_state: dict[str, Any] = {"running": False, "message": ""}

    @app.post("/api/transcribe", dependencies=[Depends(guard_mutation)])
    async def api_transcribe(body: dict[str, Any]) -> dict[str, Any]:
        """Transcribe new lecture recordings in the notes folder, on this PC (it can take minutes)."""
        _no_my_data_in_sandbox()
        from secretary import transcribe

        if transcribe_state["running"]:
            return {"ok": True, "running": True, "message": "Already transcribing. Check back in a few minutes."}
        lang = str(body.get("language") or "").strip().lower() or None
        if lang is not None and lang not in ("yue", "zh", "en", "ja"):
            raise HTTPException(status_code=400, detail="Language is yue, zh, en, ja or empty (detect).")
        transcribe_state.update(running=True, message="Transcribing…")

        def work() -> None:
            try:
                code, msg = transcribe.run_for_settings(settings, language=lang, force=body.get("force") is True)
                transcribe_state["message"] = msg
            except Exception as exc:  # noqa: BLE001 - a broken file must not leave it "running" for ever
                transcribe_state["message"] = f"Transcribing stopped ({type(exc).__name__})."
            finally:
                transcribe_state["running"] = False

        asyncio.get_running_loop().run_in_executor(None, work)
        return {"ok": True, "running": True, "message": "Transcribing started. This can take a few minutes."}

    @app.get("/api/transcribe")
    def api_transcribe_status() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return {"running": bool(transcribe_state["running"]), "message": str(transcribe_state["message"])}

    @app.get("/api/it-sheet")
    def api_it_sheet() -> HTMLResponse:
        """The security page for university IT, as a plain printable page (docs/LOYAL_UPGRADES_SPEC.md A2)."""
        _no_privacy_in_sandbox()
        from secretary import it_sheet

        conn = connect(db_path)
        try:
            return HTMLResponse(it_sheet.render_html(it_sheet.build_it_sheet(conn, settings, now=_now())))
        finally:
            conn.close()

    @app.post("/api/privacy-report/selftest", dependencies=[Depends(guard_mutation)])
    def api_privacy_selftest(body: ConfirmPayload) -> dict[str, Any]:
        """Run the offline self-test on a TEMPORARY copy of simulated data (never your real database)."""
        _no_privacy_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first: the self-test runs on simulated data.")
        return privacy_report.run_selftest(settings, now=_now())

    @app.get("/api/discord-detail")
    def api_discord_detail() -> dict[str, Any]:
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            return {"level": messages.detail_level(conn, settings), "configured": bool(settings.discord_bot_token)}
        finally:
            conn.close()

    @app.post("/api/discord-detail", dependencies=[Depends(guard_mutation)])
    def api_discord_detail_set(body: DiscordDetailPayload) -> dict[str, Any]:
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            text = commands.cmd_discord_detail(conn, body.level, now=_now())
            return {"ok": True, "level": body.level, "message": text}
        finally:
            conn.close()
