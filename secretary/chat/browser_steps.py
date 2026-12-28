"""The browser one agent task holds: opened on the first step, let go while the task waits, closed at the end."""
from __future__ import annotations

from functools import partial
from typing import Any

from secretary.collectors.cdp import CDPConnectionError
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface
from secretary.collectors.portal.links import danger_words_from
from secretary.safety.allowlist import read_url

class _LazyBrowserStepController:
    """Opens/reuses an Agent Chrome tab lazily when a computer-use step tool actually runs.

    Every browser call runs in this task's own single thread. Playwright's objects work only in the thread that made
    them, while the app starts a task in one worker thread and continues it after an approval in another; and a thread
    with a live connection cannot open a second one, which a download or a form fill in the same task needs.

    Every call has a time limit (browser_worker.py), and while the task waits for the owner `suspend` takes the
    request guard off the tab, so the tab stays usable for the owner and for the next task."""

    STEP_LIMIT_S = 45.0
    OPEN_LIMIT_S = 75.0  # may also start Agent Chrome and connect to it
    TIDY_LIMIT_S = 5.0

    def __init__(self, service: "UnifiedChatService", *, leave_open: bool = False) -> None:
        self._svc = service
        self._leave_open = leave_open  # the owner asked for a page to be opened: the last one stays
        self._opened: list[Any] = []  # tabs this task opened itself; only these are ever closed
        self._worked_in: list[Any] = []  # of those, the ones holding something for the owner (a filled box, a pressed button)
        self._inner: Any = None
        self._allowed: tuple[str, ...] = ()
        self._ctx_cm: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._reused_page: bool = False
        self._worker: Any = None
        self._suspended = False
        self._lost_page = False  # the connection was ended because the page stopped answering

    def _run(self, fn: Any, *args: Any, limit_s: float | None = None) -> Any:
        from secretary.agent_loop.browser_steps import UncertainActionError
        from secretary.collectors.browser_worker import BrowserStuckError, BrowserWorker

        if self._worker is None:
            self._worker = BrowserWorker()
        try:
            return self._worker.run(partial(fn, *args), limit_s or self.STEP_LIMIT_S)
        except BrowserStuckError:
            allowed, cm = self._allowed, self._ctx_cm
            if cm is not None:
                try:  # its driver is gone; this only tidies up, in the thread that made it
                    self._worker.run(lambda: cm.__exit__(None, None, None), self.TIDY_LIMIT_S)
                except Exception:  # noqa: BLE001
                    pass
            self._forget()
            self._allowed, self._lost_page = allowed, True
            raise UncertainActionError("The page stopped answering, so I let go of it. Open it again.") from None

    def _step(self, name: str, *args: Any, **kwargs: Any) -> Any:
        from secretary.agent_loop.tools import ToolExecutionError

        if self._lost_page:
            raise ToolExecutionError("The page stopped answering and was let go. Call open with its address first.")
        return self._run(self._checked, lambda: getattr(self._ensure(), name)(*args, **kwargs))

    def point(self, ctrl: Any) -> None:
        """Only for the drawn cursor, before a question about this control."""
        if self._inner is not None and not self._lost_page:
            self._run(lambda: self._inner.surface.point_at(ctrl), limit_s=self.TIDY_LIMIT_S)

    def suspend(self) -> None:
        """The task now waits for the owner: leave the tab as an ordinary tab until the next step."""
        inner = self._inner
        if inner is None or self._suspended:
            return
        self._suspended = True
        try:
            self._run(inner.surface.detach)
            self._run(self._keep_reading, limit_s=self.TIDY_LIMIT_S)
        except Exception:  # noqa: BLE001 - the tab or Chrome is gone, and the guard with it
            pass

    def _keep_reading(self) -> None:
        """Playwright's driver reports every tab of Chrome to this connection. When nobody reads those reports the driver
        blocks, and with it every tab opened from then on, by the owner too (the fourth one, in a real Chrome). So the
        waiting task's thread goes on reading them with a small question to the browser itself, not to a page."""
        session = self._browser.new_browser_cdp_session()
        self._worker.while_idle = lambda: session.send("Browser.getVersion")

    def _stop_reading(self) -> None:
        self._worker.while_idle = None

    def _checked(self, fn: Any) -> Any:
        """Run one step (in the browser thread). If Chrome or the tab was closed, end the task with that message
        instead of letting the planner look again and again at a page that is gone."""
        from secretary.agent_loop.tools import BrowserOfflineError

        try:
            return fn()
        except Exception:
            if self._browser is not None and not self._browser.is_connected():
                raise BrowserOfflineError("Agent Chrome was closed or stopped, so I stopped too. Start it in Settings, "
                                          "then ask me again.") from None
            if self._page is not None and self._page.is_closed():
                raise BrowserOfflineError("The tab I was working in was closed, so I stopped. Ask me again to restart.") from None
            raise

    @property
    def last_obs(self) -> Any:
        return self._inner.last_obs if self._inner is not None else None

    def _ensure(self, allowed_hosts: tuple[str, ...] | list[str] = (), target: str = "") -> Any:
        from secretary.agent_loop.browser_steps import BrowserStepController
        from secretary.agent_loop.tools import BrowserOfflineError, ToolExecutionError
        from secretary.collectors import cdp as cdp_mod

        allowed = tuple(h for h in (allowed_hosts or self._allowed) if h)
        if not allowed:
            raise ToolExecutionError("No page of the owner's Sites is open yet. Call open with the site and its link first.")
        host = read_url(target)[1] if target else None
        if (self._inner is not None and allowed == self._allowed
                and (not host or read_url(str(self._page.url))[1] in cdp_mod.same_site_hosts(host))
                and (not host or cdp_mod.tab_answers(self._page))):
            if self._suspended:
                self._stop_reading()
                self._inner.surface.attach()
                self._suspended = False
            return self._inner
        self._stop_reading()
        self._suspended = False
        if self._browser is None:
            cm = self._svc._agent_browser()
            try:
                browser = cm.__enter__()
            except CDPConnectionError:
                try:
                    running = bool(cdp_mod.open_tabs(self._svc.settings.chrome_cdp_url))
                except CDPConnectionError:
                    running = False
                if running:  # Chrome lists its tabs, but one that is frozen keeps anything from connecting
                    raise BrowserOfflineError("Agent Chrome is open, but one of its tabs has stopped responding. Close the "
                                              "tab that is stuck (or restart Agent Chrome), then ask me again.") from None
                raise BrowserOfflineError("I could not reach Agent Chrome. Start it in Settings, then ask me again.") from None
            self._ctx_cm = cm
            self._browser = browser
        elif self._inner is not None:
            self._inner.surface.detach()
            self._inner = None
            self._close_blank_tab()
        bctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        existing = cdp_mod.find_open_tab(bctx, host) if host else cdp_mod.find_signed_in_tab(bctx, allowed)
        self._reused_page = existing is not None
        self._page = page = (
            existing if existing is not None else bctx.new_page() if self._leave_open else cdp_mod.quiet_tab(bctx))
        if existing is None:
            self._opened.append(page)
        self._allowed = allowed
        extra_danger = danger_words_from(self._svc.settings.portal_danger_words)
        surface = PlaywrightBrowserSurface(
            page,
            allowed_hosts=allowed,
            extra_danger=extra_danger,
            sso_auto=bool(getattr(self._svc.settings, "polyu_sso_auto", True)),
        )
        self._inner = BrowserStepController(surface, allowed_hosts=allowed)
        return self._inner

    def _close_blank_tab(self) -> None:
        """A tab this task opened for a page that never came. A tab of the owner's is never closed."""
        try:
            if self._page is not None and not self._reused_page and str(self._page.url).startswith("about:"):
                self._page.close()
        except Exception:  # noqa: BLE001 - already gone
            pass

    def _close_own_tabs(self) -> None:
        """Close the tabs this task opened and only read. Kept: a tab that holds something for the owner (a filled form, a
        page they asked to have opened, the one copy of a sign-in page) and Chrome's last tab, which would end Chrome."""
        from secretary.collectors import cdp as cdp_mod

        for page in self._opened:
            try:
                others = [p for p in page.context.pages if p is not page and not p.is_closed()]
                if page.is_closed() or not others or any(p is page for p in self._worked_in) or (self._leave_open and page is self._page):
                    continue
                url = str(page.url)
                if not url.startswith("about:") and cdp_mod.tab_answers(page):
                    copies = [p for p in others if str(p.url).split("?")[0].split("#")[0] == url.split("?")[0].split("#")[0]]
                    if not copies and cdp_mod.page_signin_verdict(url, page.title() or "", page.content() or "") == "signed_out":
                        continue
                page.close()
            except Exception:  # noqa: BLE001 - already gone, or not answering: it is found and used again next time
                continue

    def keep_open(self) -> None:
        """The next step on the page is the owner's own: leave it there for them."""
        self._leave_open = True

    def _work(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """A step that can leave something in the tab for the owner to see or finish."""
        if self._page is not None:
            self._worked_in.append(self._page)
        return self._step(name, *args, **kwargs)

    def open_url(self, url: str, allowed_hosts: tuple[str, ...] | list[str]) -> Any:
        self._lost_page = False
        return self._run(self._checked, lambda: self._ensure(allowed_hosts, url).open_url(url, allowed_hosts),
                         limit_s=self.OPEN_LIMIT_S)

    def open_together(self, url: str, also: list[str], allowed_hosts: tuple[str, ...] | list[str]) -> Any:
        self._lost_page = False
        return self._run(self._checked, lambda: self._ensure(allowed_hosts, url).open_together(url, also, allowed_hosts),
                         limit_s=self.OPEN_LIMIT_S)

    def look(self) -> Any:
        return self._step("look")

    def click(self, ctrl: Any, expected_hash: str, *, approved: bool = False) -> Any:
        return (self._work if approved else self._step)("click", ctrl, expected_hash, approved=approved)

    def type_text(self, ctrl: Any, text: str, expected_hash: str, *, approved: bool = False) -> Any:
        return self._work("type_text", ctrl, text, expected_hash, approved=approved)

    def choose(self, ctrl: Any, option: str, expected_hash: str, *, approved: bool = False) -> Any:
        return self._work("choose", ctrl, option, expected_hash, approved=approved)

    def press_key(self, key: str, expected_hash: str, *, approved: bool = False, in_form: bool = False) -> Any:
        return self._work("press_key", key, expected_hash, approved=approved, in_form=in_form)

    def scroll(self, direction: str) -> Any:
        return self._step("scroll", direction)

    def back(self) -> Any:
        return self._step("back")

    def switch_tab(self, direction: str = "next") -> Any:
        return self._step("switch_tab", direction)

    def screenshot(self) -> bytes:
        return self._step("screenshot")

    def element_at(self, x: int, y: int) -> Any:
        return self._step("element_at", x, y)

    def click_at(self, x: int, y: int, expected_hash: str, expected_label: str, *, approved: bool = False) -> Any:
        return self._work("click_at", x, y, expected_hash, expected_label, approved=approved)

    def fill_at(self, x: int, y: int, text: str, expected_hash: str, expected_label: str, *, approved: bool = False) -> Any:
        return self._work("fill_at", x, y, text, expected_hash, expected_label, approved=approved)

    def close(self) -> None:
        if self._inner is not None and getattr(self._inner, "surface", None) is not None:
            detach = getattr(self._inner.surface, "detach", None)
            if callable(detach):
                try:
                    self._run(detach)
                except Exception:  # noqa: BLE001
                    pass
        if self._reused_page and self._page is not None:
            # Never close the user's own already-open tab; just detach our CDP connection.
            pass
        if self._ctx_cm is not None:
            try:
                self._run(self._close_blank_tab, limit_s=self.TIDY_LIMIT_S)
                if self._opened:
                    self._run(self._close_own_tabs, limit_s=self.TIDY_LIMIT_S * 2)
            except Exception:  # noqa: BLE001
                pass
        if self._ctx_cm is not None:
            try:
                self._run(self._ctx_cm.__exit__, None, None, None)
            except Exception:  # noqa: BLE001
                pass
        self._forget()

    def abort(self) -> None:
        """End the connection from another thread, so a step that is still running fails now."""
        if self._worker is not None:
            self._worker.end_connection()

    def _forget(self) -> None:
        self._ctx_cm = self._inner = self._browser = self._page = None
        self._opened, self._worked_in = [], []
        self._reused_page = self._suspended = self._lost_page = False
        if self._worker is not None:
            self._worker.finish()
            self._worker = None
        self._allowed = ()
