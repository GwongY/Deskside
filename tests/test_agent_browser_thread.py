"""The app's own browser controller: one thread for every call, and plain words when Chrome is gone. No browser needed."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from chat_patch import patch_chat
from secretary.agent_loop.tools import BrowserOfflineError, ToolExecutionError
from secretary.chat import service as svc_mod
from secretary.collectors.cdp import CDPConnectionError

HOST = "canvas.polyu.edu.hk"


class _World:
    def __init__(self, monkeypatch) -> None:
        self.threads: set[int] = set()
        self.connected, self.closed, self.boom = True, False, False
        self.pages = []

        def new_page():
            page = SimpleNamespace(is_closed=lambda: self.closed, url="about:blank", detached=False)
            self.pages.append(page)
            return page

        browser = SimpleNamespace(contexts=[SimpleNamespace(new_page=new_page)], is_connected=lambda: self.connected)
        world = self

        @contextmanager
        def connect(_url):
            world.threads.add(threading.get_ident())
            yield browser
            world.threads.add(threading.get_ident())

        class Surface:
            def __init__(self, _page, **_kw) -> None:
                self.page = _page

            def detach(self):
                self.page.detached = True

            def goto(self, _url) -> None:
                self.page.url = _url
                world.threads.add(threading.get_ident())

            def observe(self):
                world.threads.add(threading.get_ident())
                if world.boom:
                    raise RuntimeError("Target closed")
                return SimpleNamespace(snapshot_hash="h")

        patch_chat(monkeypatch, "connect_cdp", connect)
        patch_chat(monkeypatch, "PlaywrightBrowserSurface", Surface)
        settings = SimpleNamespace(chrome_cdp_url="http://127.0.0.1:9333", portal_danger_words="")
        self.ctrl = svc_mod._LazyBrowserStepController(svc_mod.UnifiedChatService(":memory:", settings))


def test_cross_site_open_keeps_the_previous_tab_even_with_shared_hosts(monkeypatch):
    w = _World(monkeypatch)
    hosts = [HOST, "learn.polyu.edu.hk"]
    w.ctrl.open_url(f"https://{HOST}/", hosts)
    w.ctrl.open_url("https://learn.polyu.edu.hk/", hosts)
    assert [p.url for p in w.pages] == [f"https://{HOST}/", "https://learn.polyu.edu.hk/"]
    assert w.pages[0].detached and not w.pages[1].detached
    w.ctrl.close()


def test_every_browser_call_runs_in_one_thread_of_its_own(monkeypatch):
    w = _World(monkeypatch)
    w.ctrl.open_url(f"https://{HOST}/", [HOST])
    t = threading.Thread(target=w.ctrl.look)  # the app continues an approved task in another worker thread
    t.start()
    t.join()
    w.ctrl.close()
    assert len(w.threads) == 1 and threading.get_ident() not in w.threads


@pytest.mark.parametrize(("change", "words"), [({"connected": False}, "Start it in Settings"), ({"closed": True}, "tab")])
def test_a_closed_browser_or_tab_ends_the_task_with_plain_words(monkeypatch, change, words):
    w = _World(monkeypatch)
    w.ctrl.open_url(f"https://{HOST}/", [HOST])
    w.boom = True
    for k, v in change.items():
        setattr(w, k, v)
    with pytest.raises(BrowserOfflineError, match=words):
        w.ctrl.look()
    w.ctrl.close()


def test_before_any_page_is_open_and_when_chrome_is_not_running(monkeypatch):
    w = _World(monkeypatch)
    with pytest.raises(ToolExecutionError, match="Call open"):
        w.ctrl.look()

    @contextmanager
    def refuse(_url):
        raise CDPConnectionError("refused")
        yield

    patch_chat(monkeypatch, "connect_cdp", refuse)
    for _ in range(2):  # a failed start leaves nothing half open
        with pytest.raises(BrowserOfflineError, match="Start it in Settings"):
            w.ctrl.open_url(f"https://{HOST}/", [HOST])
    w.ctrl.close()


def test_the_loop_stops_at_once_when_chrome_is_not_running(tmp_path):
    from secretary.agent_loop.runner import run_agent_loop
    from secretary.agent_loop.schemas import PlannerCall
    from tests.test_agent_loop_reliability import _loop_ctx

    ctx = _loop_ctx(tmp_path, "check Canvas", None)
    ctx.browser_steps.open_url = lambda *_a: (_ for _ in ()).throw(BrowserOfflineError("Start it in Settings."))
    calls = []

    def planner(_m, _n):
        calls.append(1)
        return PlannerCall(tool="open", args={"site": "PolyU Canvas", "url": "https://canvas.polyu.edu.hk/"}), None

    r = run_agent_loop("check Canvas", ctx, planner=planner, computer_use=True, mode="live")
    assert r.status == "stopped_no_browser" and r.answer == "Start it in Settings." and len(calls) == 1


def test_a_download_uses_the_real_link_not_a_guess(tmp_path):
    from secretary.agent_loop.schemas import DownloadArgs
    from secretary.agent_loop.tools import _link_from_a_read_page
    from tests.test_agent_loop_reliability import _link, _loop_ctx, _page

    ctx = _loop_ctx(tmp_path, "save the week 5 sheet", None)
    guess = "https://canvas.polyu.edu.hk/files/week5.pdf"
    with pytest.raises(ToolExecutionError, match="guessed"):
        _link_from_a_read_page(DownloadArgs(site="Canvas", url=guess), ctx)
    ctx.session.note_page(_page("files", _link("COMP1011_wk4.pdf"), _link("COMP1011_wk5.pdf")))
    ctx.session.seen_links["https://canvas.polyu.edu.hk/files/88/download"] = "Essay brief.docx"
    get = lambda **kw: _link_from_a_read_page(DownloadArgs(site="Canvas", **kw), ctx)  # noqa: E731
    assert get(file_hint="COMP1011_wk5.pdf", url=guess).endswith("COMP1011_wk5.pdf")
    assert get(file_hint="essay brief") == "https://canvas.polyu.edu.hk/files/88/download"
    with pytest.raises(ToolExecutionError):
        get(file_hint="COMP1011")  # two files match: ask again, never pick one


# --- 24 Dec: seventeen tabs after ten messages. A site's open tab is used again, and a task closes the tabs it opened. ---

OUTLOOK = ["outlook.office.com", "outlook.cloud.microsoft"]
LOGIN = "<html><body><a href='/login'>Login</a></body></html>"
SIGNED_IN = "<html><body><a href='/logout'>Log out</a></body></html>"


class _Tab:
    def __init__(self, world, url="about:blank", html=SIGNED_IN) -> None:
        self.context, self.url, self.html, self.closed = world, url, html, False

    def is_closed(self):
        return self.closed

    def title(self):
        return ""

    def content(self):
        return self.html

    def close(self):
        self.closed = True
        self.context.pages.remove(self)


class _Chrome:
    """One browser that outlives the tasks, as Agent Chrome does. `lands` maps an address to where it ends up."""

    def __init__(self, monkeypatch, *owner_urls: str) -> None:
        self.pages: list = []
        self.lands = {"https://outlook.office.com/mail/": "https://outlook.cloud.microsoft/mail/"}
        self.login_hosts = {"estudent.example.edu"}
        self.owner = [self._add(u) for u in owner_urls]
        browser = SimpleNamespace(contexts=[self], is_connected=lambda: True)

        @contextmanager
        def connect(_url):
            yield browser

        chrome = self

        class Surface:
            def __init__(self, page, **_kw) -> None:
                self.page = page

            def attach(self):
                pass

            detach = attach

            def goto(self, url):
                self.page.url = chrome.lands.get(url, url)
                self.page.html = LOGIN if any(h in url for h in chrome.login_hosts) else SIGNED_IN

            def observe(self):
                return SimpleNamespace(snapshot_hash="h", url=self.page.url, controls=(), title="", text="")

            def fill(self, *_a, **_kw):
                pass

        patch_chat(monkeypatch, "connect_cdp", connect)
        patch_chat(monkeypatch, "PlaywrightBrowserSurface", Surface)
        settings = SimpleNamespace(chrome_cdp_url="http://127.0.0.1:9333", portal_danger_words="")
        self.svc = svc_mod.UnifiedChatService(":memory:", settings)

    def _add(self, url="about:blank"):
        self.pages.append(_Tab(self, url))
        return self.pages[-1]

    new_page = _add

    def task(self, *urls: str, **kw):
        ctrl = svc_mod._LazyBrowserStepController(self.svc, **kw)
        for u in urls:
            ctrl.open_url(u, OUTLOOK if "outlook" in u else [u.split("/")[2]])
        return ctrl


def test_ten_tasks_do_not_pile_up_tabs(monkeypatch):
    c = _Chrome(monkeypatch, "https://canvas.example.edu/", "https://outlook.cloud.microsoft/mail/")
    for _ in range(10):
        c.task("https://outlook.office.com/mail/", "https://estudent.example.edu/", "https://learn.example.edu/",
               "https://outlook.office.com/mail/").close()
    # the owner's two tabs, and the one copy of the sign-in page they still have to use
    assert [p.url for p in c.pages] == ["https://canvas.example.edu/", "https://outlook.cloud.microsoft/mail/", "https://estudent.example.edu/"]
    assert c.pages[:2] == c.owner


def test_a_tab_with_something_for_the_owner_stays_open(monkeypatch):
    form = "https://forms.example.edu/a"
    c = _Chrome(monkeypatch, "https://canvas.example.edu/")
    filled = c.task(form)
    filled.type_text(SimpleNamespace(n=1, label="Name", kind="input", tier="T1", url="", in_form=True), "x", "h")
    filled.close()
    assert form in [p.url for p in c.pages]
    c.task("https://a.example.edu/", "https://b.example.edu/", leave_open=True).close()  # "open my B page"
    stop = c.task("https://pay.example.edu/")
    stop.keep_open()  # the next button there is the owner's own
    stop.close()
    left = [p.url for p in c.pages]
    assert "https://b.example.edu/" in left and "https://pay.example.edu/" in left and "https://a.example.edu/" not in left


def test_the_last_tab_is_never_closed(monkeypatch):
    c = _Chrome(monkeypatch)
    c.task("https://learn.example.edu/").close()
    assert len(c.pages) == 1  # closing it would end Agent Chrome


@pytest.mark.parametrize(("request_text", "stays"), [
    ("open my Canvas", True), ("Go to the library page", True), ("Go a bit further into the usual places.", False),
    ("For anything you find, show me why.", False), ("Morning, look around and tell me what matters", False)])
def test_only_a_request_to_open_a_page_keeps_it(request_text, stays):
    from secretary.chat.service_loop import _WANTS_IT_OPEN_RE

    assert (_WANTS_IT_OPEN_RE.search(request_text) is not None) is stays


def test_a_waiting_task_keeps_reading_so_that_new_tabs_can_load(monkeypatch):
    """24 Dec, found with a real Chrome: nobody read the waiting task's connection, and the fourth new tab hung."""
    import time

    c = _Chrome(monkeypatch, "https://canvas.example.edu/")
    asked: list[int] = []
    ctrl = c.task("https://learn.example.edu/")
    session = SimpleNamespace(send=lambda _m: asked.append(threading.get_ident()))
    ctrl._browser.new_browser_cdp_session = lambda: session
    time.sleep(0.3)
    assert not asked  # a running task reads with every step
    ctrl.suspend()
    time.sleep(0.6)
    assert len(asked) >= 2 and set(asked) == {ctrl._worker._thread.ident}
    ctrl.look()
    seen = len(asked)
    time.sleep(0.3)
    assert len(asked) == seen
    ctrl.suspend()
    session.send = lambda _m: (_ for _ in ()).throw(RuntimeError("Chrome is gone"))
    time.sleep(0.4)
    assert ctrl._worker.while_idle is None and ctrl._worker._thread.is_alive()
    ctrl.close()


def test_a_new_tab_of_the_agent_opens_behind_and_falls_back_to_an_ordinary_one():
    """An ordinary new tab brings a minimised Agent Chrome to the front of the owner's screen."""
    from contextlib import contextmanager
    from types import SimpleNamespace as N

    from secretary.collectors.cdp import quiet_tab

    sent = []

    class Cdp:
        def send(self, name, params=None):
            sent.append((name, params))
            return {"targetInfo": {"browserContextId": "home"}}

        def detach(self):
            pass

    @contextmanager
    def expect_page(timeout):
        yield N(value="quiet")

    good = N(pages=["tab"], new_cdp_session=lambda _p: Cdp(), expect_page=expect_page, new_page=lambda: "ordinary")
    assert quiet_tab(good) == "quiet"
    assert sent[-1] == ("Target.createTarget", {"url": "about:blank", "background": True, "browserContextId": "home"})
    assert quiet_tab(N(pages=[], new_page=lambda: "ordinary")) == "ordinary"


def test_agent_code_never_opens_an_ordinary_tab_or_brings_one_forward():
    """Kept on purpose: pages the owner asked to see or finish, teaching, sending through Outlook, the separate unsubscribe Chrome."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "secretary"
    kept = {"browser_steps.py", "service_loop.py", "service_portal.py", "teach.py", "privacy_report.py", "unsubscribe.py", "cdp.py", "send_mail.py"}
    loud = {f.name for f in root.rglob("*.py") if re.search(r"\.new_page\(\)|bring_to_front", f.read_text(encoding="utf-8"))}
    assert loud <= kept, loud - kept
