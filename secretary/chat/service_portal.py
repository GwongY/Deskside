"""School sites and Outlook on the web from chat: open, sign in, read, and approved browser steps.

A part of `UnifiedChatService` (chat/service.py), which holds the shared state these methods use.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from contextlib import ExitStack, contextmanager
from dataclasses import replace as dc_replace
from datetime import datetime
from typing import Any

from secretary import recipe_admin, site_admin
from secretary.chat.agui_stream import IntentExecutionResult
from secretary.chat.intents import (
    GeneralHelpIntent, IntentUnion, OpenSitesIntent, RunPortalGoalIntent, ShowRecipeIntent,
    SignInHandbackIntent, TeachSiteIntent,
)
from secretary.chat.portal_answers import (
    BROWSER_STEP_TTL_S, PendingBrowserStep, PendingSignIn, SIGNIN_TTL_S, _AUTH_BLOCK_RE, _finish_read,
    _page_end_summary, _portal_reply, _t3_step_words, browser_step_arguments, browser_step_offer, signin_card,
    signin_text,
)
from secretary.chat.routing import _LOCAL_DATA_RE, _NAMED_GOAL_RE, _ON_SITE_RE, _TASK_VERB_RE
from secretary.collectors.cdp import CDPConnectionError, connect_cdp
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface, execute_approved_action
from secretary.collectors.portal.links import danger_words_from
from secretary.collectors.sites import SiteError
from secretary.email_address import is_plain_address
from secretary.safety.allowlist import is_site_url_allowed, normalize_url, read_url
from secretary.store import repo
from secretary.store.db import connect


class PortalMixin:
    def _portal_hosts(self, conn: sqlite3.Connection, now: datetime) -> tuple[str, ...]:
        repo.ensure_default_sites(conn, now=now)
        return tuple(dict.fromkeys(h for s in repo.list_sites(conn) if s.enabled for h in s.allowed_hosts if h))

    def _vision_ready(self) -> bool:
        """Is the screen-reading helper answering on this PC? Asked once per browser run (about a second at most),
        so a helper that is off is skipped with a plain reason instead of a network error."""
        from secretary.llm.client import server_status

        try:
            return bool(server_status(getattr(self.settings, "vision_base_url", "http://127.0.0.1:8092/v1"),
                                      timeout_s=0.25).get("up"))
        except Exception:  # noqa: BLE001
            return False

    def _drive_portal(self, page, surface, goal: str, allowed_hosts: tuple[str, ...], *, max_steps: int = 20,  # noqa: ANN001
                      approved: tuple[Any, ...] = (), allow_download: bool = False):
        """Run the agent loop on this open tab (`agent_loop/site_goal.py`), then add what code can read from the page."""
        from secretary.agent_loop.browser_steps import ComputerUseSession
        from secretary.agent_loop.gate import find_site, site_to_dict
        from secretary.agent_loop.site_goal import run_site_goal

        vision_on = self._vision_ready()
        ctx = self._build_loop_context(goal, session=ComputerUseSession(), browser_steps=surface)
        if (allow_download and self.allow_network
                and getattr(page, "context", None) is not None
                and hasattr(page.context, "request")):
            def _page_download_fetcher(site: dict[str, Any], args: Any) -> tuple[str, bytes]:
                from secretary.agent_loop.gate import _site_allowed_hosts
                from secretary.agent_loop.tools import MAX_DOWNLOAD_BYTES, ToolExecutionError
                from secretary.collectors.portal.download import DownloadRefused, fetch_site_file

                url = (args.url or "").strip()
                if not url:
                    raise ToolExecutionError(
                        f"Which file? Open it on {site.get('name', 'the site')}, copy its address, and ask me again with it.")
                try:
                    name, data = fetch_site_file(page.context.request, url, _site_allowed_hosts(site),
                                                 max_bytes=MAX_DOWNLOAD_BYTES)
                except DownloadRefused as exc:
                    raise ToolExecutionError(str(exc)) from None
                return name or args.file_hint or "download.pdf", data

            ctx.download_fetcher = _page_download_fetcher
        if not vision_on:
            ctx.point_fn = None
        conn = connect(self.db_path)
        try:
            ctx.session.current_site = find_site([site_to_dict(x) for x in repo.list_sites(conn)], "",
                                                 str(getattr(page, "url", "") or ""))
        finally:
            conn.close()
        res = run_site_goal(goal, surface=surface, allowed_hosts=allowed_hosts, ctx=ctx, max_steps=max_steps,
                            approved=approved, allow_download=allow_download)
        resumed = int(getattr(surface, "sso_resumed", 0) or 0)
        if resumed:
            # the agent pressed PolyU's password-less Login itself (Settings switch on): kept in the activity log
            try:
                conn = connect(self.db_path)
                try:
                    repo.audit(conn, "agent", "polyu_sso_resumed",
                               {"site": ", ".join(allowed_hosts[:2]), "count": resumed,
                                "password_page": bool(surface.signin_seen)}, now=self._now())
                finally:
                    conn.close()
            except Exception:  # noqa: BLE001 - the read goes on even if the log line cannot be written
                pass
        if surface.signin_seen and res.status not in ("done", "needs_approval"):
            res.status = "signed_out"
        if res.status in ("stuck", "max_steps", "error") and not vision_on:
            res.reason = (res.reason + "; " if res.reason else "") + "vision_off"
        if res.status in ("done", "stuck", "max_steps", "error") and not res.extracted and not res.answer:
            # Nothing was read into a table: look once more at the page it ended on, so the answer can name that
            # page and the subjects listed there (read by code, never pressed).
            try:
                end = surface.observe()
                res.extracted["page_end"] = _page_end_summary(end.title, end.text, goal)
            except Exception:  # noqa: BLE001 - the page went away; the plain answer still stands
                pass
        return _finish_read(res, goal)

    def _start_agent_chrome(self) -> tuple[int, str]:
        import socket
        from secretary import chrome_launcher

        def up(host: str, port: int) -> bool:
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    return True
            except OSError:
                return False

        if not self.allow_network:
            return 1, "Live browser actions are disabled."
        return chrome_launcher.launch(self.settings, tcp_probe=up)

    @contextmanager
    def _agent_browser(self):
        """Retry connection only, never replay an action that already started."""
        with ExitStack() as stack:
            try:
                browser = stack.enter_context(connect_cdp(self.settings.chrome_cdp_url))
            except CDPConnectionError:
                code, _ = self._start_agent_chrome()
                if code:
                    raise
                browser = stack.enter_context(connect_cdp(self.settings.chrome_cdp_url))
            yield browser

    def _open_sites(self, conn: sqlite3.Connection, intent: OpenSitesIntent) -> str:
        from secretary.collectors import cdp

        if not self.allow_network or not self.settings.computer_use_enabled:
            return "Live browser actions are disabled."
        sites = {s.name: s for s in repo.list_sites(conn, enabled_only=True)}
        targets = {name: sites[name].start_url for name in intent.names if name in sites
                   and is_site_url_allowed(sites[name].start_url, sites[name].allowed_hosts)}
        zh = intent.reply_language == "zh-HK"
        if not targets:
            return "未有可用嘅網站。" if zh else "None of those sites is enabled with an allowed start address."
        self._last_open = tuple(targets)
        urls = list(targets.values())
        try:
            try:
                states = cdp.open_site_tabs(self.settings.chrome_cdp_url, urls)
            except CDPConnectionError:
                code, msg = self._start_agent_chrome()
                if code:
                    return msg
                states = cdp.open_site_tabs(self.settings.chrome_cdp_url, urls)
        except CDPConnectionError:
            return "連唔到 Agent Chrome。" if zh else "I couldn't reach Agent Chrome after trying to start it."
        results = dict(zip(targets, states))
        labels = ({"existing": "已開啟", "opened": "已開新分頁", "failed": "未能打開"} if zh else
                  {"existing": "already open", "opened": "opened in a new tab", "failed": "couldn't open"})
        return "\n".join(f"{name}: {labels[results.get(name, 'failed')]}" for name in intent.names)

    def _run_portal_goal(self, conn: sqlite3.Connection, intent: RunPortalGoalIntent,
                         now: datetime) -> tuple[str, dict[str, Any] | None]:
        text, offer, _signin = self._run_portal_goal_full(conn, intent, now)
        return text, offer

    def _run_portal_goal_full(self, conn: sqlite3.Connection, intent: RunPortalGoalIntent, now: datetime,
                              *, allow_download: bool = False
                              ) -> tuple[str, dict[str, Any] | None, PendingSignIn | None]:
        """Run the agent loop in a new Agent Chrome tab for a pasted URL
        inside configured `allowed_hosts`. T0 auto, T2 pauses with a signed approval card, T3 stays blocked.
        Returns the reply and, when a step waits for the owner, the card offer for that exact step."""
        zh = intent.reply_language == "zh-HK"
        if not self.allow_network:
            return ("公開 sandbox 唔開瀏覽器操作。" if zh else
                    "Live browser actions are off in the public sandbox."), None, None
        target_url = normalize_url(intent.url)
        if not target_url:
            return ("呢條連結格式唔啱，未有打開。" if zh else "That URL is not valid, so I did not open it."), None, None
        allowed_hosts = self._portal_hosts(conn, now)
        if not is_site_url_allowed(target_url, allowed_hosts):
            return (
                f"呢個網址唔喺你設定嘅 allowed_hosts 入面：{target_url}。請先喺 Sites 加入呢個網站先再試。"
                if zh else
                f"That URL is not in your configured allowed_hosts: {target_url}. Add the site in Sites first."
            ), None, None
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        connected = False
        try:
            with self._agent_browser() as browser:
                connected = True
                ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                from secretary.collectors import cdp as cdp_mod

                existing = cdp_mod.find_signed_in_tab(ctx, cdp_mod.same_site_hosts(read_url(target_url)[1]))
                reused = existing is not None
                page = existing if reused else cdp_mod.quiet_tab(ctx)
                surface = None
                res = None
                last_url = None
                try:
                    # The guard (no form posts, no off-site moves) is on before the first page loads.
                    surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed_hosts, extra_danger=extra_danger,
                                                    sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                    surface.goto(target_url)
                    if allow_download:
                        res = self._drive_portal(page, surface, intent.goal, allowed_hosts, allow_download=True)
                    else:
                        res = self._drive_portal(page, surface, intent.goal, allowed_hosts)
                    last_url = str(getattr(page, "url", "") or "") or None
                finally:
                    detach = getattr(surface, "detach", None) if surface is not None else None
                    if callable(detach):
                        detach()
                    # Keep the tab open when reused or when the owner has something to do in it.
                    if (not reused) and (res is None or res.status not in ("signed_out", "needs_approval", "blocked")):
                        try:
                            page.close()
                        except Exception:
                            pass
        except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused / timeout
            if isinstance(exc, CDPConnectionError) and not connected:
                pending = self._remember_signin(conn, target_url, now=now, goal=intent.goal,
                                                signin_url=None, zh=zh, kind="browser")
                return "", None, pending
            if connected:
                return ("Agent Chrome 已連線，但未能讀取網站。請檢查網頁再試。" if zh else
                        "Agent Chrome connected, but I couldn't read the site. Check the page and try again."), None, None
            return (
                f"連唔到 Agent Chrome 或執行失敗（{type(exc).__name__}）。請先開 Agent Chrome（port 9333）再試。"
                if zh else
                f"Could not run on Agent Chrome ({type(exc).__name__}). Start it in Settings -> Agent Chrome "
                "(or say \"open sign in\") and try again."
            ), None, None
        offer = self._remember_browser_step(res, intent.goal, allowed_hosts, zh=zh, now=now)
        signin = None
        if res.status == "signed_out":
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh)
        elif res.status == "blocked" and _AUTH_BLOCK_RE.search(res.reason or ""):
            # the blocked control was a sign-in (a Login button next to a password box): the owner signs in
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh)
        elif res.status == "blocked":  # a T3 step (confirm, pay, drop, withdraw): the owner may do it by hand
            signin = self._remember_signin(conn, target_url, now=now, goal=intent.goal, signin_url=last_url, zh=zh,
                                           kind="your_step", step=_t3_step_words(res.reason, zh=zh))
        return _portal_reply(res, zh=zh, card=offer is not None), offer, signin

    # -- the sign-in hand-off: the agent pauses, the owner signs in by hand in Agent Chrome, then says "done" --

    def _site_for(self, conn: sqlite3.Connection, url: str | None = None, name: str | None = None, *,
                  now: datetime):  # noqa: ANN202
        repo.ensure_default_sites(conn, now=now)
        sites = [x for x in repo.list_sites(conn) if x.enabled]
        if name:
            found = site_admin.find_site(conn, name)
            return found if found is not None and found.enabled else None
        host = (read_url(url or "")[1] or "").lower()
        from secretary.collectors.cdp import host_matches

        return next((x for x in sites if any(host_matches(host, h) for h in x.allowed_hosts if h)), None)

    def _remember_signin(self, conn: sqlite3.Connection, url: str | None, *, now: datetime, goal: str | None,
                         signin_url: str | None, zh: bool, site=None, kind: str = "sign_in",  # noqa: ANN001
                         step: str = "") -> PendingSignIn:
        site = site or self._site_for(conn, url, now=now)
        host = (read_url(url or "")[1] or "").lower()
        p = PendingSignIn(
            id=secrets.token_hex(6), site_name=site.name if site else (host or "this site"),
            start_url=site.start_url if site else (url or ""),
            signin_url=signin_url if signin_url and signin_url.startswith("https://") else None,
            site_hosts=tuple(site.allowed_hosts) if site else ((host,) if host else ()),
            signin_hosts=tuple(site.signin_hosts) if site else (), goal=goal, target_url=url, zh=zh,
            created=self._now(), kind=kind, step=step)
        self._signins.clear()  # one hand-off at a time: the newest replaces any older one
        self._signins[p.id] = p
        return p

    def pending_signin(self, sid: str | None = None) -> PendingSignIn | None:
        now = self._now()
        for k in [k for k, v in self._signins.items() if (now - v.created).total_seconds() > SIGNIN_TTL_S]:
            self._signins.pop(k, None)
        if sid is not None:
            return self._signins.get(sid)
        return max(self._signins.values(), key=lambda v: v.created) if self._signins else None

    def open_signin(self, sid: str | None = None) -> dict[str, Any]:
        """Bring the sign-in page up in Agent Chrome (start Agent Chrome first if it is closed). Opens only the
        site's own sign-in tab or start page; never types, never clicks."""
        p = self.pending_signin(sid)
        if p is None:
            return {"ok": False, "message": "That sign-in card has expired. Ask me again and I make a new one."}
        if not self.allow_network:
            return {"ok": False, "message": "The public sandbox does not open a browser."}
        code, msg = self._start_agent_chrome()
        if code:
            return {"ok": False, "message": msg}
        from secretary.collectors.cdp import host_matches

        hosts = tuple(p.site_hosts) + tuple(p.signin_hosts)
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                pages = [pg for ctx in browser.contexts for pg in ctx.pages]
                mine = [pg for pg in pages if p.signin_url and str(getattr(pg, "url", "")) == p.signin_url]
                if not mine:
                    mine = [pg for pg in pages
                            if any(host_matches((read_url(str(getattr(pg, "url", "")))[1] or "").lower(), h)
                                   for h in hosts if h)]
                if mine:
                    page = mine[-1]
                else:
                    if not p.start_url.startswith("https://"):
                        return {"ok": False, "message": "This site has no https start page to open."}
                    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                    page = ctx.new_page()
                    page.goto(p.start_url, wait_until="domcontentloaded", timeout=20_000)
                page.bring_to_front()
        except Exception as exc:  # noqa: BLE001 - Chrome closed / CDP refused / timeout
            return {"ok": False, "message": f"Could not reach Agent Chrome ({type(exc).__name__}). Start it in "
                                            "Settings -> Agent Chrome and press the button again."}
        if p.kind == "browser":
            return {"ok": True, "message": (f"已打開 {p.site_name}。如有需要請自行登入，準備好就講「搞掂」。"
                    if p.zh else f"{p.site_name} is open. Sign in yourself if needed, then reply “done” to retry.")}
        return {"ok": True, "message": ("Agent Chrome 已經打開咗登入頁。你自己登入，然後撳「我登入咗」或者回覆「登入咗」。"
                                        if p.zh else
                                        f"{p.site_name} is open in Agent Chrome. Sign in there yourself, then press "
                                        "\"I've signed in\" or reply \"done\".")}

    def _signin_state(self, p: PendingSignIn) -> str:
        """signed_in | signed_out | signing_in | not_open | no_chrome, from the open tabs' address and title."""
        from secretary.collectors import cdp as cdp_mod
        from secretary.collectors.sites import Site

        try:
            tabs = cdp_mod.open_tabs(self.settings.chrome_cdp_url)
        except cdp_mod.CDPConnectionError:
            return "no_chrome"
        try:  # read the pages themselves (never clicked): a Login button alone is not signed in
            tabs = cdp_mod.tabs_with_pages(self.settings.chrome_cdp_url, (*p.site_hosts, *p.signin_hosts))
        except Exception:  # noqa: BLE001 - keep the address-and-title view
            pass
        fake = Site(id=None, name=p.site_name, start_url=p.start_url or "https://invalid/", kind="other",
                    allowed_hosts=p.site_hosts, signin_hosts=p.signin_hosts)
        states = cdp_mod.site_signin_states([fake], tabs)
        return states[0]["state"] if states else "not_open"

    def _detect_and_save_outlook_account(self, conn: sqlite3.Connection) -> str:
        cur = self.settings.outlook_send_account.strip()
        local = cur.split("@", 1)[0].lower() if "@" in cur else ""
        corrupted = bool(cur) and (local.startswith(("olk-", "owa-")) or "stringsinformation" in local)
        if cur and not corrupted:
            return cur
        if corrupted:
            self.settings.outlook_send_account = ""
        if not self.allow_network:
            return ""
        from secretary.collectors import cdp as cdp_mod

        addr = cdp_mod.outlook_signed_in_email(self.settings.chrome_cdp_url)
        if addr and is_plain_address(addr):
            self.settings.outlook_send_account = addr
            try:
                repo.set_setting(conn, "override.outlook_send_account", addr)
            except Exception:  # noqa: BLE001 - best-effort persistence
                pass
            return addr
        return ""

    @staticmethod
    def _row_matches_words(text: str, words: tuple[str, ...]) -> bool:
        if not words:
            return True
        low = text.lower()
        for w in words:
            wl = (w or "").strip().lower()
            if not wl:
                continue
            if re.search(r"[\u4e00-\u9fff]", wl):
                if wl in low:
                    return True
            elif re.search(rf"\b{re.escape(wl)}\b", low):
                return True
        return False

    @staticmethod
    def _summarize_mail_rows(rows: list[str]) -> str:
        """Clean and group mail/notification rows so repeated course/sender names appear once."""
        from secretary.collectors.portal.browser_surface import strip_mail_noise

        parsed: list[tuple[str, str, bool, str]] = []
        time_re = re.compile(
            r"\b(\d{1,2}:\d{2}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:\s+\d{4})?)\b",
            re.I,
        )
        for raw in rows:
            s = strip_mail_noise(raw)
            if not s:
                continue
            unread = False
            if re.match(r"^unread\b", s, re.I):
                unread = True
                s = re.sub(r"^unread\b[\s:,-]*", "", s, count=1, flags=re.I).strip()
            tm = time_re.search(s)
            ts = tm.group(1) if tm else ""
            if tm:
                s = (s[:tm.start()] + " " + s[tm.end():]).strip(" |-–—:,")
                s = " ".join(s.split())
            # Strip trailing repeated prefix if Outlook/Gmail repeats the course/list title after ":" or ","
            group = ""
            subj = s
            # Pattern: "GROUP Subject: GROUP" or "GROUP Subject, GROUP" (greedy so full course title wins)
            m_rep = re.match(r"^([A-Z0-9][A-Z0-9 &/'\-]{8,90})\s+(.+?)\s*[:,\-]\s*\1\b.*$", s)
            if m_rep:
                group = m_rep.group(1).strip()
                subj = m_rep.group(2).strip(" |-–—:,")
            else:
                # Pattern: "GROUP Subject: ..." where a leading chunk starts the subject
                m_grp = re.match(r"^([A-Z][A-Z0-9 &/'\-]{10,80})\s+(.+)$", s)
                if m_grp:
                    group = m_grp.group(1).strip()
                    subj = m_grp.group(2).strip(" |-–—:,")
                    if group.lower() in subj.lower():
                        subj = re.sub(rf"\s*[:,\-]?\s*{re.escape(group)}\b.*$", "", subj, flags=re.I).strip(" |-–—:,")
            subj = re.sub(r"\s*[:,\-]\s*$", "", subj).strip()
            if not subj:
                subj = group
                group = ""
            parsed.append((group, subj[:140], unread, ts))

        # Keep grouping only when a group appears in >= 2 rows; otherwise list standalone.
        counts: dict[str, int] = {}
        for g, _sub, _u, _t in parsed:
            if g:
                counts[g.casefold()] = counts.get(g.casefold(), 0) + 1

        grouped_order: list[str] = []
        grouped_items: dict[str, list[str]] = {}
        standalone: list[str] = []
        for g, sub, unread, ts in parsed:
            line = f"{sub}{' (unread)' if unread else ''}{f' — {ts}' if ts else ''}"
            if g and counts.get(g.casefold(), 0) >= 2:
                key = g.casefold()
                if key not in grouped_items:
                    grouped_order.append(g)
                    grouped_items[key] = []
                if line not in grouped_items[key]:
                    grouped_items[key].append(line)
            else:
                full = f"{g}: {line}" if g else line
                if full not in standalone:
                    standalone.append(full)

        out: list[str] = []
        for g in grouped_order:
            items = grouped_items[g.casefold()]
            out.append(f"**{g}** ({len(items)} notification{'s' if len(items) != 1 else ''})")
            for it in items:
                out.append(f"- {it}")
        for it in standalone:
            out.append(f"- {it}")
        return "\n".join(out)

    def _live_outlook_inbox_lines(
        self,
        *,
        query_words: tuple[str, ...] = (),
        course: str | None = None,
        limit: int = 8,
    ) -> list[str]:
        """Read-only snapshot of rows from any open signed-in webmail tab (never opens or clicks)."""
        if not self.allow_network:
            return []
        try:
            from secretary.collectors import cdp as cdp_mod
            from secretary.collectors.portal.browser_surface import extract_list_rows, strip_mail_noise
            from secretary.collectors.sites import OUTLOOK_HOSTS

            mail_hosts = (*OUTLOOK_HOSTS, "mail.google.com")
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                bctx = browser.contexts[0] if browser.contexts else None
                if bctx is None:
                    return []
                pg = cdp_mod.find_signed_in_tab(bctx, mail_hosts)
                if pg is None:
                    return []
                rows = extract_list_rows(pg.content() or "", max_rows=25)
        except Exception:  # noqa: BLE001 - Chrome offline or tab closing
            return []
        cleaned = [strip_mail_noise(r)[:220] for r in rows]
        cleaned = [ln for ln in cleaned if ln]
        if not query_words:
            return cleaned[:limit]
        matched = [ln for ln in cleaned if self._row_matches_words(ln, query_words)]
        if course:
            key = course.replace(" ", "").lower()
            course_hits = [ln for ln in matched if key in ln.replace(" ", "").lower()]
            if course_hits:
                return course_hits[:limit]
        return matched[:limit]

    def _signin_handback(self, conn: sqlite3.Connection, intent: SignInHandbackIntent,
                         now: datetime) -> IntentExecutionResult:
        zh = intent.reply_language == "zh-HK"
        p = self.pending_signin()
        if intent.action == "open":
            if intent.site:  # "open sign in for Blackboard": a new hand-off for that site, no task to resume
                site = self._site_for(conn, name=intent.site, now=now)
                if site is None:
                    return self._text_result(site_admin.unknown_site_text(conn, intent.site), "sign_in")
                if p is None or p.site_name != site.name:
                    p = self._remember_signin(conn, site.start_url, now=now, goal=None, signin_url=None, zh=zh,
                                              site=site)
            if p is None:
                repo.ensure_default_sites(conn, now=now)
                sites = repo.list_sites(conn, enabled_only=True)
                signed_out = [s for s in sites if s.last_status == "signed_out"]
                chosen = signed_out[0] if signed_out else (sites[0] if len(sites) == 1 else None)
                if chosen is not None:
                    p = self._remember_signin(conn, chosen.start_url, now=now, goal=None, signin_url=None, zh=zh,
                                              site=chosen)
                elif sites:
                    names = ", ".join(s.name for s in sites)
                    return self._text_result(
                        f"我唔會代你打密碼。你想開邊個網站登入？（{names}）講「開 <網站> 登入頁」，或者去 Settings → Agent Chrome 撳 Open to sign in。"
                        if zh else
                        f"I never type passwords for you. Tell me which site to open — e.g. \"open sign in for {sites[0].name}\" "
                        f"({names}) — or open Settings → Agent Chrome and press Open to sign in.",
                        "sign_in",
                    )
                else:
                    return self._text_result(
                        "你仲未加入任何網站。去 Settings → Mail account 或者 Setup guide 先加入 Outlook 或你嘅學校網站。"
                        if zh else
                        "No sites are added yet. Open Settings → Mail account (or the setup guide) to add Outlook or your school site first.",
                        "sign_in",
                    )
            if p.kind != "browser" and self.allow_network and self._signin_state(p) == "signed_in":
                self._signins.pop(p.id, None)
                if "outlook" in p.site_name.casefold():
                    acct = self._detect_and_save_outlook_account(conn)
                    acct_note = f" ({acct})" if acct else ""
                    lines = self._live_outlook_inbox_lines(limit=6)
                    if lines:
                        summary = self._summarize_mail_rows(lines)
                        msg = (
                            f"你已經登入咗 Outlook{acct_note}。最新收件匣電郵：\n{summary}"
                            if zh else
                            f"You're already signed in to Outlook{acct_note}. Latest inbox emails:\n{summary}"
                        )
                    else:
                        msg = (
                            f"你已經登入咗 Outlook{acct_note}。話我知你想查邊封電郵。"
                            if zh else
                            f"You're already signed in to Outlook{acct_note}. Ask me what you want to check in your inbox."
                        )
                    return self._text_result(msg, "sign_in")
                return self._text_result(
                    f"你已經登入咗 {p.site_name}。" if zh else f"You're already signed in to {p.site_name}.",
                    "sign_in",
                )
            out = self.open_signin(p.id)
            return IntentExecutionResult(summary_text=out["message"], card_tool_name="render_signin_card",
                                         card_payload=signin_card(p, note=out["message"] if p.kind == "browser"
                                                                  or not out["ok"] else ""))
        if p is None:
            return self._text_result("冇登入等緊你，或者張登入卡已經過咗 15 分鐘。再叫我做一次就得。" if zh else
                                     "No sign-in is waiting (a sign-in card lasts 15 minutes). Ask me again and I "
                                     "pause at the sign-in page.", "sign_in")
        if intent.action == "cancel":
            self._signins.pop(p.id, None)
            return self._text_result("好，取消咗，我冇再做嗰件事。" if zh else
                                     f"Cancelled. I did not carry on with {p.site_name}.", "sign_in")
        if p.kind == "your_step":  # the owner did (or skipped) the T3 step by hand: nothing is pressed by the agent
            self._signins.pop(p.id, None)
            return self._text_result("多謝，嗰一步係你自己做，我冇撳任何嘢。" if zh else
                                     f"Thanks. {p.step} was yours to do; I did not press anything.", "sign_in")
        # hand-back ("done"): check, then carry on with the same task
        if p.goal and p.target_url:
            self._signins.pop(p.id, None)
            text, offer, again = self._run_portal_goal_full(
                conn, RunPortalGoalIntent(url=p.target_url, goal=p.goal, reply_language="zh-HK" if zh else "en"), now)
            if again is not None:
                if again.kind == "browser":
                    return IntentExecutionResult(summary_text=signin_text(again), card_tool_name="render_signin_card",
                                                 card_payload=signin_card(again))
                note = ("我仲見到登入頁，即係未登入好。" if zh else
                        f"You still look signed out of {again.site_name}: the tab is on the sign-in page.")
                return IntentExecutionResult(summary_text=note + "\n" + signin_text(again),
                                             card_tool_name="render_signin_card",
                                             card_payload=signin_card(again, note=note))
            head = "多謝，你已經登入，我繼續做。" if zh else "Thanks, you're signed in. I carried on:"
            return dc_replace(self._text_result(text if p.kind == "browser" else head + "\n" + text,
                                                "portal_goal"), offer=offer)
        state = self._signin_state(p)
        if state == "signed_in":
            self._signins.pop(p.id, None)
            extra = ""
            if "outlook" in p.site_name.casefold():
                acct = self._detect_and_save_outlook_account(conn)
                if acct:
                    extra = (f" 已自動記低你嘅 Outlook 帳戶（{acct}）。" if zh else
                             f" Detected your Outlook account ({acct}) for drafts and sending.")
                lines = self._live_outlook_inbox_lines(limit=5)
                if lines:
                    head_lines = "\n最新收件匣電郵：\n" if zh else "\nLatest emails in your inbox:\n"
                    extra += head_lines + self._summarize_mail_rows(lines)
            return self._text_result((f"已確認你登入咗 {p.site_name}。下次收集會讀佢。{extra}" if zh else
                                     f"Checked: you're signed in to {p.site_name}. The next collect reads it.{extra}"),
                                     "sign_in")
        note = {"no_chrome": "Agent Chrome is not open, so I can't see the sign-in.",
                "not_open": f"I can't see a {p.site_name} tab in Agent Chrome.",
                "unknown": f"I can't tell yet: the {p.site_name} page shows no Sign out. Open the page you use "
                           "after signing in, then reply \"done\" again.",
                }.get(state, f"You still look signed out of {p.site_name}: the tab is on the sign-in page.")
        if zh:
            note = {"no_chrome": "Agent Chrome 未開，我睇唔到你登入咗未。",
                    "not_open": f"Agent Chrome 冇 {p.site_name} 嘅分頁。",
                    "unknown": f"我未分到：{p.site_name} 個頁面冇「登出」。打開你登入後用嘅頁面，再回覆「登入咗」。"
                    }.get(state, "我仲見到登入頁，即係未登入好。")
        return IntentExecutionResult(summary_text=note + "\n" + signin_text(p), card_tool_name="render_signin_card",
                                     card_payload=signin_card(p, note=note))

    # -- browser steps that wait for the owner (signed T2 card, then carried on in the same tab) --

    def _remember_browser_step(self, res, goal: str, allowed_hosts: tuple[str, ...], *, zh: bool,  # noqa: ANN001
                               now: datetime, approved: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        if res.status != "needs_approval" or res.approval_request is None:
            return None
        steps = self._browser_steps
        now = self._now()  # the card's own clock: the tab is live now, whatever day the request carries
        for k in [k for k, v in steps.items() if (now - v.created).total_seconds() > BROWSER_STEP_TTL_S]:
            steps.pop(k, None)
        step = PendingBrowserStep(id=secrets.token_hex(6), approval=res.approval_request, goal=goal,
                                  allowed_hosts=allowed_hosts, zh=zh, created=now, approved=approved)
        steps[step.id] = step
        return browser_step_offer(step)

    def latest_browser_step_offer(self) -> dict[str, Any] | None:
        steps = self._browser_steps
        now = self._now()
        live = [v for v in steps.values() if (now - v.created).total_seconds() <= BROWSER_STEP_TTL_S]
        return browser_step_offer(max(live, key=lambda v: v.created)) if live else None

    def _execute_browser_step(self, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Runs only after a verified, single-use approval of this exact step. Finds the tab that is
        still open at that step, checks the page and the element again, does the one step, then lets the
        agent carry on with the same limits."""
        steps = self._browser_steps
        step = steps.pop(str(target), None)
        if step is None:
            return {"ok": False, "message": "That browser step has expired. Ask me again from the start."}
        if browser_step_arguments(step.approval) != {k: arguments.get(k) for k in browser_step_arguments(step.approval)}:
            return {"ok": False, "message": "The approval does not match that browser step, so nothing was done."}
        zh = step.zh
        extra_danger = danger_words_from(self.settings.portal_danger_words)
        try:
            with connect_cdp(self.settings.chrome_cdp_url) as browser:
                pages = [pg for ctx in browser.contexts for pg in ctx.pages
                         if str(getattr(pg, "url", "")) == step.approval.url]
                if not pages:
                    return {"ok": False, "message": ("嗰個分頁已經閂咗，冇做任何嘢。" if zh else
                                                     "That tab is closed, so nothing was done.")}
                page = pages[-1]
                surface = PlaywrightBrowserSurface(page, allowed_hosts=step.allowed_hosts, extra_danger=extra_danger,
                                                    sso_auto=bool(getattr(self.settings, "polyu_sso_auto", True)))
                outcome = execute_approved_action(surface, step.approval)
                if outcome.status != "ok" and surface.signin_seen:
                    return {"ok": False, "message": (
                        "學校登入頁要你打密碼（之前嘅登入已經過期）。喺 Agent Chrome 自己登入，再叫我。" if zh else
                        "Your school's sign-in page asked for your password (the saved sign-in has ended). Sign in yourself in Agent "
                        "Chrome (Settings -> Agent Chrome -> Open to sign in), then ask me again.")}
                if outcome.status != "ok":
                    msg = {"stale": "The page changed since you approved, so I did not press it.",
                           "blocked": f"I stopped at that step ({outcome.message or 'it is blocked'})."}.get(
                        outcome.status, f"The step did not run ({outcome.message}).")
                    return {"ok": False, "message": msg}
                res = self._drive_portal(page, surface, step.goal, step.allowed_hosts, max_steps=12,
                                         approved=(*step.approved, step.approval))
                if res.status not in ("signed_out", "needs_approval"):
                    try:
                        page.close()
                    except Exception:
                        pass
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"Could not reach Agent Chrome ({type(exc).__name__})."}
        offer = self._remember_browser_step(res, step.goal, step.allowed_hosts, zh=zh, now=self._now(),
                                            approved=(*step.approved, step.approval))
        text = _portal_reply(res, zh=zh, card=False)
        if offer is not None:
            text += ("\n講「繼續瀏覽器步驟」攞下一張批准卡。" if zh else
                     "\nSay \"continue browser step\" to get the approval card for the next step.")
        return {"ok": True, "message": text}

    def _recipe_command(self, conn: sqlite3.Connection, intent: IntentUnion, now: datetime) -> str:
        """Show (T0), start or cancel teaching, replay (T1): nothing here stores a recipe."""
        repo.ensure_default_sites(conn, now=now)
        site = site_admin.find_site(conn, intent.name)
        if site is None:
            return site_admin.unknown_site_text(conn, intent.name)
        if isinstance(intent, ShowRecipeIntent):
            return recipe_admin.describe_recipe(site)
        if not self.allow_network:
            return "Teaching and replaying sites are off in the public sandbox."
        try:
            if isinstance(intent, TeachSiteIntent):
                if intent.action == "cancel":
                    return recipe_admin.teach_cancel(conn, site, db_key=str(self.db_path), now=now)
                return recipe_admin.teach_start(conn, site, db_key=str(self.db_path),
                                                cdp_url=self.settings.chrome_cdp_url, now=now)
            return recipe_admin.replay(conn, site, cdp_url=self.settings.chrome_cdp_url, now=now,
                                       extra_danger=danger_words_from(self.settings.portal_danger_words))["message"]
        except SiteError as exc:
            return str(exc)

    def _named_site_goal(self, text: str, lang: str) -> IntentUnion | None:
        """"open PolyU eStudent and recommend a course to add to my cart": a browse task on one of the owner's
        own sites, named instead of pasted. It runs from that site's start page with the same limits as a pasted
        address (reads by itself, changes wait for a card, T3 never)."""
        m = _NAMED_GOAL_RE.match(text or "")
        if m:
            candidates, goal = [m.group("site").strip(" ,")], m.group("goal").strip()
        else:
            # "find a suitable course on eStudent and add it to my cart": a task verb and "on/in <site>"
            if not _TASK_VERB_RE.search(text or "") or _LOCAL_DATA_RE.search(text or ""):
                return None  # "show my deadlines on Canvas" is answered from mail and portal data already read
            candidates = [x.group("site").strip(" ,") for x in _ON_SITE_RE.finditer(text or "")]
            goal = (text or "").strip()
        if len(goal) < 3 or not candidates:
            return None
        from secretary.collectors import sites as site_profiles

        conn = connect(self.db_path)
        site = None
        try:
            repo.ensure_default_sites(conn, now=self._now())
            enabled = [x for x in repo.list_sites(conn) if x.enabled]
            codes = {c.casefold() for c in site_profiles.school_domains()}
            my_hosts = [site_profiles.host_of(x.start_url) for x in enabled]
            for raw_name in candidates:
                key = " ".join(w for w in raw_name.casefold().split() if w not in codes and w != "my")
                site = next((x for x in enabled if x.name.casefold() in (key, raw_name.casefold())), None)
                if site is not None:
                    break
                portal, _options = site_profiles.find_portal(raw_name, hosts=my_hosts)
                if portal is not None:
                    site = next((x for x in enabled if
                                 site_profiles.host_of(x.start_url) == site_profiles.host_of(portal["start_url"])), None)
                    if site is None:
                        say = f"add my {portal['school']} {portal['label']}"
                        return GeneralHelpIntent(reply_language=lang, clarification_prompt=(
                            f"{portal['label']} 未喺你嘅 Sites。講「{say}」，批准張卡，再叫我。"
                            if lang == "zh-HK" else
                            f"{portal['label']} is not in your Sites yet. Say \"{say}\", "
                            "approve the card, then ask me again."))
                    break
        finally:
            conn.close()
        if site is None:
            return None
        return RunPortalGoalIntent(url=site.start_url, goal=f"{goal} (on {site.name})"[:400], reply_language=lang)
