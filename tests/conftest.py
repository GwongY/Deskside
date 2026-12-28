import pytest

from helpers import make_adder
from secretary.store.db import connect


@pytest.fixture(autouse=True)
def _no_current_request():
    """A request id set by one test (secretary.requestlog) must not leak into the next."""
    from secretary import requestlog

    requestlog.CURRENT.set(None)
    yield
    requestlog.CURRENT.set(None)


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def add_item(conn):
    return make_adder(conn)


@pytest.fixture(autouse=True)
def _egress_ledger_off():
    """The network ledger installs a process-wide audit hook (it cannot be removed). Whatever a test did to
    it, switch it off again so no later test is blocked or counted."""
    yield
    from secretary.safety import egress

    egress.reset_for_tests()


@pytest.fixture(autouse=True)
def _guard_header_on_test_clients(request, monkeypatch):
    """Every mutating route needs X-Secretary-Request: 1 (docs/HARDENING_BATCH2_SPEC.md D1), as the page sends
    it. Test clients carry it by default; a test about the guard itself is marked `raw_client` and sends what
    it chooses."""
    if request.node.get_closest_marker("raw_client"):
        yield
        return
    from starlette.testclient import TestClient

    original = TestClient.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.headers.setdefault("X-Secretary-Request", "1")

    monkeypatch.setattr(TestClient, "__init__", init)
    yield


@pytest.fixture(autouse=True)
def _light_export_kdf(request, monkeypatch):
    """The export password's scrypt needs 32 MB per call; dozens of calls failed with a malloc error on Bosco's PC
    (Dec 21) while the app, Agent Chrome, the bot and the model were running. Tests use a light cost (1 MB) that
    still exercises every code path; a test marked real_kdf keeps the app's own cost."""
    if request.node.get_closest_marker("real_kdf") is None:
        from secretary import mydata

        monkeypatch.setattr(mydata, "SCRYPT_N", 2 ** 10)
    yield


@pytest.fixture(autouse=True)
def _never_show_a_real_notification(monkeypatch):
    """No test may put a notification on this PC's screen; a test about sending uses its own notifier."""
    from secretary import win_notify

    monkeypatch.setattr(win_notify.WindowsReminderNotifier, "send", lambda self, **_k: (False, "test"))


@pytest.fixture(autouse=True)
def _never_open_a_real_browser(monkeypatch):
    """No test may open a page in the owner's browser."""
    from secretary.dashboard import source_link

    monkeypatch.setattr(source_link.webbrowser, "open", lambda *a, **k: False)


@pytest.fixture(autouse=True)
def _never_load_the_real_ai(monkeypatch):
    """No test may load the model on this PC: its program and files could come from the owner's .env.
    A test about on-demand loading sets its own (fake) files."""
    from secretary.llm import on_demand

    monkeypatch.setenv("LLAMA_SERVER_BIN", "")
    monkeypatch.setenv("LLM_MODEL_FILE", "")
    monkeypatch.setattr(on_demand, "gpu", lambda *a, **k: None)
    monkeypatch.setenv("VISION_MODEL_FILE", "")


@pytest.fixture(autouse=True)
def _never_list_or_open_real_apps(monkeypatch):
    """No test may read this PC's Start menu or start a program from it."""
    from secretary.collectors.desktop import start_apps

    monkeypatch.setattr(start_apps, "installed_apps", lambda: [])
    monkeypatch.setattr(start_apps, "open_windows", lambda: [])
    yield


@pytest.fixture(autouse=True)
def _never_write_in_a_real_window(monkeypatch):
    """No test may look at the window this PC's owner works in, or put text there; a test brings its own pretend one."""
    from secretary.collectors.desktop import clicked

    def refuse():
        raise AssertionError("a test reached the real screen")

    monkeypatch.setattr(clicked, "SUPPORTED", False)
    monkeypatch.setattr(clicked, "CLICKED", clicked.Clicked(refuse))


@pytest.fixture(autouse=True)
def _no_live_agent_chrome(monkeypatch):
    """No test reaches a real Agent Chrome left open on this PC (port 9333): its tabs would change what the test
    sees (Bosco's Dec 20 PC run: an open eStudent sign-in tab failed test_agent_chrome_endpoints). A test that
    wants a browser patches connect_cdp, open_tabs or tabs_with_pages itself, or passes a mock transport."""
    from secretary.collectors import cdp

    class _NoBrowser:
        def __enter__(self):
            raise cdp.CDPConnectionError("tests never connect to a live Agent Chrome")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(cdp, "sync_playwright", lambda: _NoBrowser())
    real_open_tabs = cdp.open_tabs

    def open_tabs(cdp_url, *, transport=None):
        if transport is None:
            raise cdp.CDPConnectionError("tests never list a live Agent Chrome's tabs")
        return real_open_tabs(cdp_url, transport=transport)

    monkeypatch.setattr(cdp, "open_tabs", open_tabs)
    real_new_tab = cdp.open_new_tab

    def open_new_tab(cdp_url, target, *, transport=None):
        if transport is None:
            raise cdp.CDPConnectionError("tests never open a tab in a live Agent Chrome")
        return real_new_tab(cdp_url, target, transport=transport)

    monkeypatch.setattr(cdp, "open_new_tab", open_new_tab)
    real_site_tabs = cdp.open_site_tabs

    def open_site_tabs(cdp_url, targets, *, transport=None):
        if transport is None:
            raise cdp.CDPConnectionError("tests never open live sites")
        return real_site_tabs(cdp_url, targets, transport=transport)

    monkeypatch.setattr(cdp, "open_site_tabs", open_site_tabs)
    from secretary.chat.service import UnifiedChatService
    monkeypatch.setattr(UnifiedChatService, "_start_agent_chrome", lambda self: (1, "Offline test"))


# Two sites a student added (PolyU Canvas, then PolyU Blackboard). The app seeds no site for a new student any
# more (no school is assumed, Dec 21); many older tests were written against these two, so they are seeded here
# unless a test is marked real_default_sites (those check the app's own empty default).

@pytest.fixture(autouse=True)
def _student_sites(request, monkeypatch):
    if request.node.get_closest_marker("real_default_sites") is None:
        from secretary.collectors import sites
        from secretary.collectors.sites import Site, SIGNIN_BY_SCHOOL

        signin = SIGNIN_BY_SCHOOL["PolyU"]
        monkeypatch.setattr(sites, "DEFAULT_SITES", (
            Site(id=None, name="Canvas", start_url="https://canvas.polyu.edu.hk", kind="canvas",
                 allowed_hosts=("canvas.polyu.edu.hk",), signin_hosts=signin),
            Site(id=None, name="Blackboard", start_url="https://learn.polyu.edu.hk", kind="blackboard",
                 allowed_hosts=("learn.polyu.edu.hk",), signin_hosts=signin)))
    yield


@pytest.fixture(autouse=True)
def _never_look_through_this_pc(monkeypatch, tmp_path):
    """No test may list, open or change a real file of this PC, or run one of its programs, through secretary.pc."""
    from secretary.pc import look, places

    empty = tmp_path / "pc-home"
    monkeypatch.setattr(places, "home", lambda: empty)
    monkeypatch.setattr(places, "drives", lambda: [])
    monkeypatch.setattr(places, "known", lambda name: empty if name == "home" else
                        (empty / places.KNOWN[name][0] if name in places.KNOWN else None))

    from pathlib import Path

    # On Windows the temp folder itself is in AppData, a private place: only what is below the made-up home counts.
    real = places.is_private

    def is_private(path):
        below = Path(empty.anchor) / path.relative_to(empty) if path.is_relative_to(empty) else path
        return real(below) or any(places._under(path, p) for p in places.app_places())

    monkeypatch.setattr(places, "is_private", is_private)

    def refuse(*_a, **_k):
        raise AssertionError("a test reached the real PC")

    for name in ("run_tool", "_start", "show_in_folder"):
        monkeypatch.setattr(look, name, refuse)
    yield
