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
