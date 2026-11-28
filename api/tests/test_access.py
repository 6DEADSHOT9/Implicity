import base64
import logging

from fastapi.testclient import TestClient
from implicity_api.app import create_app

PASSCODE = "correct horse battery staple"
LOCAL = ("127.0.0.1", 50000)
OTHER_DEVICE = ("192.168.1.20", 50000)


def client(address, passcode=PASSCODE, **kwargs):
    return TestClient(create_app(passcode=passcode), client=address, **kwargs)


def basic(passcode, user=""):
    token = base64.b64encode(f"{user}:{passcode}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_the_machine_itself_needs_no_passcode():
    for address in (LOCAL, ("::1", 50000), ("::ffff:127.0.0.1", 50000)):
        with client(address) as local:
            assert local.get("/health").status_code == 200


def test_another_device_is_refused_without_the_passcode():
    with client(OTHER_DEVICE) as remote:
        response = remote.get("/health")
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic")
        assert remote.get("/health", headers=basic("wrong")).status_code == 401
        assert (
            remote.get("/health", headers={"Authorization": "Basic !!"}).status_code
            == 401
        )
        assert remote.get("/api/conversations").status_code == 401


def test_another_device_is_accepted_with_the_passcode():
    with client(OTHER_DEVICE) as remote:
        assert remote.get("/health", headers=basic(PASSCODE)).status_code == 200
        # The browser's prompt sends any username; only the passcode counts.
        assert remote.get("/health", headers=basic(PASSCODE, "me")).status_code == 200


def test_without_a_configured_passcode_other_devices_are_always_refused():
    with client(OTHER_DEVICE, passcode=None) as remote:
        assert remote.get("/health", headers=basic("")).status_code == 401
        assert remote.get("/health", headers=basic("anything")).status_code == 401
    with client(LOCAL, passcode=None) as local:
        assert local.get("/health").status_code == 200


def test_a_proxy_on_the_machine_does_not_make_other_devices_local():
    forwarded = {"X-Forwarded-For": OTHER_DEVICE[0]}
    with client(LOCAL) as proxy:
        assert proxy.get("/health", headers=forwarded).status_code == 401
        assert (
            proxy.get("/health", headers={**forwarded, **basic(PASSCODE)}).status_code
            == 200
        )
        assert (
            proxy.get("/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code
            == 200
        )


def test_another_device_cannot_claim_to_be_local_by_header():
    with client(OTHER_DEVICE) as remote:
        assert (
            remote.get("/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code
            == 401
        )


def test_the_passcode_is_never_logged(caplog):
    with caplog.at_level(logging.DEBUG), client(OTHER_DEVICE) as remote:
        remote.get("/health", headers=basic("wrong-guess"))
        remote.get("/health", headers=basic(PASSCODE))
    assert PASSCODE not in caplog.text
    assert "wrong-guess" not in caplog.text


def test_the_passcode_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("IMPLICITY_PASSCODE", "from-env")
    with TestClient(create_app(), client=OTHER_DEVICE) as remote:
        assert remote.get("/health").status_code == 401
        assert remote.get("/health", headers=basic("from-env")).status_code == 200


def test_hermes_reaches_the_tool_server_without_the_passcode():
    with client(OTHER_DEVICE) as remote:
        assert remote.get("/mcp").status_code != 401
