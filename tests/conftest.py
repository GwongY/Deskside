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
