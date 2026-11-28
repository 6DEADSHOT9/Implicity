import pytest
from starlette.testclient import TestClient


@pytest.fixture(autouse=True)
def requests_come_from_this_machine(monkeypatch):
    """Tests are the person on this machine; test_access.py picks its own address."""
    init = TestClient.__init__

    def from_loopback(self, *args, **kwargs):
        kwargs.setdefault("client", ("127.0.0.1", 50000))
        init(self, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", from_loopback)
