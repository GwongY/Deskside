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
        from secretary.store import vault_lock

        monkeypatch.setattr(mydata, "SCRYPT_N", 2 ** 10)
        monkeypatch.setattr(vault_lock, "_SCRYPT_N", 2 ** 10)
    yield


@pytest.fixture(scope="session", autouse=True)
def _session_offline_guards(tmp_path_factory):
    """Process-wide offline guards applied once per worker instead of on every test."""
    from pathlib import Path
    from urllib.parse import urlparse

    from secretary import __main__ as cli_main, win_notify
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import cdp
    from secretary.collectors.desktop import clicked, start_apps
    from secretary.dashboard import setup_status, source_link
    from secretary.llm import client as llm_client, server as model_server
    from secretary.pc import look, places
    from secretary.store import db as campus_db, finance_db

    mp = pytest.MonkeyPatch()
    try:
        # Skip fsyncs on throwaway test databases (SQLite/SQLCipher/account vaults).
        mp.setattr(campus_db, "_TEST_SYNC_OFF", True)
        mp.setattr(finance_db, "_TEST_SYNC_OFF", True)

        # No test may put a notification on this PC's screen; a test about sending uses its own notifier.
        mp.setattr(win_notify.WindowsReminderNotifier, "send", lambda self, **_k: (False, "test"))

        # No test may open a page in the owner's browser.
        mp.setattr(source_link.webbrowser, "open", lambda *a, **k: False)

        # No test may read this PC's Start menu or start a program from it.
        mp.setattr(start_apps, "installed_apps", lambda: [])
        mp.setattr(start_apps, "open_windows", lambda: [])

        # No test may look at the window this PC's owner works in, or put text there.
        def refuse_screen():
            raise AssertionError("a test reached the real screen")

        mp.setattr(clicked, "SUPPORTED", False)
        mp.setattr(clicked, "CLICKED", clicked.Clicked(refuse_screen))

        # No test reaches a real Agent Chrome left open on this PC (port 9333).
        class _NoBrowser:
            def __enter__(self):
                raise cdp.CDPConnectionError("tests never connect to a live Agent Chrome")

            def __exit__(self, *exc):
                return False

        mp.setattr(cdp, "sync_playwright", lambda: _NoBrowser())
        real_open_tabs = cdp.open_tabs

        def open_tabs(cdp_url, *, transport=None):
            if transport is None:
                raise cdp.CDPConnectionError("tests never list a live Agent Chrome's tabs")
            return real_open_tabs(cdp_url, transport=transport)

        mp.setattr(cdp, "open_tabs", open_tabs)
        real_new_tab = cdp.open_new_tab

        def open_new_tab(cdp_url, target, *, transport=None):
            if transport is None:
                raise cdp.CDPConnectionError("tests never open a tab in a live Agent Chrome")
            return real_new_tab(cdp_url, target, transport=transport)

        mp.setattr(cdp, "open_new_tab", open_new_tab)
        real_site_tabs = cdp.open_site_tabs

        def open_site_tabs(cdp_url, targets, *, transport=None):
            if transport is None:
                raise cdp.CDPConnectionError("tests never open live sites")
            return real_site_tabs(cdp_url, targets, transport=transport)

        mp.setattr(cdp, "open_site_tabs", open_site_tabs)
        mp.setattr(UnifiedChatService, "_start_agent_chrome", lambda self: (1, "Offline test"))

        # Fail fast on closed default loopback ports (8080, 8081, 9333) instead of waiting for TCP SYN retries.
        real_tcp_open = cli_main._tcp_open

        def fast_tcp_open(host, port, timeout_s=1.0):
            if str(host).strip().lower() in ("127.0.0.1", "localhost", "::1") and int(port) in (8080, 8081, 9333):
                return False
            return real_tcp_open(host, port, timeout_s=timeout_s)

        mp.setattr(cli_main, "_tcp_open", fast_tcp_open)
        mp.setattr(setup_status, "_tcp_open", fast_tcp_open)

        real_server_status = llm_client.server_status

        def fast_server_status(base_url, *, timeout_s=1.5, transport=None):
            if transport is None:
                parsed = urlparse(str(base_url))
                host = (parsed.hostname or "").lower()
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if host in ("127.0.0.1", "localhost", "::1") and port in (8080, 8081):
                    return {"up": False, "models": [], "adapters": [], "error": "offline"}
            return real_server_status(base_url, timeout_s=timeout_s, transport=transport)

        mp.setattr(llm_client, "server_status", fast_server_status)
        mp.setattr(model_server, "server_status", fast_server_status)

        # No test may list, open or change a real file of this PC, or run one of its programs, through secretary.pc.
        empty = tmp_path_factory.mktemp("pc-home")
        mp.setattr(places, "home", lambda: empty)
        mp.setattr(places, "drives", lambda: [])
        mp.setattr(places, "known", lambda name: empty if name == "home" else
                   (empty / places.KNOWN[name][0] if name in places.KNOWN else None))

        # On Windows the temp folder itself is in AppData, a private place: only what is below the made-up home counts.
        real_is_private = places.is_private

        def is_private(path):
            below = Path(empty.anchor) / path.relative_to(empty) if path.is_relative_to(empty) else path
            return real_is_private(below) or any(places._under(path, p) for p in places.app_places())

        mp.setattr(places, "is_private", is_private)

        def refuse_pc(*_a, **_k):
            raise AssertionError("a test reached the real PC")

        for name in ("run_tool", "_start", "show_in_folder"):
            mp.setattr(look, name, refuse_pc)

        yield
    finally:
        mp.undo()


@pytest.fixture(autouse=True)
def _never_load_the_real_ai(monkeypatch):
    """No test may load the model on this PC: its program and files could come from the owner's .env.
    A test about on-demand loading sets its own (fake) files."""
    from secretary.llm import on_demand

    monkeypatch.setenv("LLAMA_SERVER_BIN", "")
    monkeypatch.setenv("LLM_MODEL_FILE", "")
    monkeypatch.setattr(on_demand, "gpu", lambda *a, **k: None)
    monkeypatch.setenv("VISION_MODEL_FILE", "")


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
