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
