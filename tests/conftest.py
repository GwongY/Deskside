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
