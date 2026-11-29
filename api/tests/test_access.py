import base64
import logging

from fastapi.testclient import TestClient
from implicity_api.app import create_app

PASSCODE = "correct horse battery staple"
LOCAL = ("127.0.0.1", 50000)
OTHER_DEVICE = ("192.168.1.20", 50000)


def client(address, passcode=PASSCODE, **kwargs):
    return TestClient(create_app(passcode=passcode), client=address, **kwargs)


PROXY = ("172.18.0.3", 50000)
SECRET = "proxy-shared-secret"


def proxied(address, secret=SECRET, **kwargs):
    return TestClient(
        create_app(passcode=PASSCODE, proxy_secret=SECRET), client=PROXY, **kwargs
    ), {"X-Implicity-Proxy-Secret": secret, "X-Forwarded-For": address}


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


def test_a_forwarded_address_is_not_believed_without_the_proxy_secret():
    forwarded = {"X-Forwarded-For": OTHER_DEVICE[0]}
    with client(LOCAL) as proxy:
        assert proxy.get("/health", headers=forwarded).status_code == 401
        with_passcode = {**forwarded, **basic(PASSCODE)}
        assert proxy.get("/health", headers=with_passcode).status_code == 200
        # Naming a local caller is not believed without the proxy secret.
        assert (
            proxy.get("/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code
            == 401
        )


def test_another_device_cannot_claim_to_be_local_by_header():
    with client(OTHER_DEVICE) as remote:
        assert (
            remote.get("/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code
            == 401
        )


def test_the_passcode_is_never_logged_in_any_form(caplog):
    with caplog.at_level(logging.DEBUG), client(OTHER_DEVICE) as remote:
        for given in ("wrong-guess", PASSCODE):
            remote.get("/health", headers=basic(given))
            remote.get("/health", headers=basic(given, "me"))
    secrets = [PASSCODE, "wrong-guess"]
    # The Authorization value carries a reversible copy of the passcode.
    secrets += [
        basic(given, user)["Authorization"] for given in secrets for user in ("", "me")
    ]
    secrets += [value.split(" ")[1] for value in secrets if value.startswith("Basic ")]
    for secret in secrets:
        assert secret not in caplog.text


def test_the_passcode_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("IMPLICITY_PASSCODE", "from-env")
    with TestClient(create_app(), client=OTHER_DEVICE) as remote:
        assert remote.get("/health").status_code == 401
        assert remote.get("/health", headers=basic("from-env")).status_code == 200


def test_hermes_reaches_the_tool_server_directly_without_the_passcode():
    # Hermes calls the API itself over the internal network: no proxy in between.
    with client(OTHER_DEVICE) as hermes:
        assert hermes.get("/mcp").status_code != 401


def test_the_tool_server_is_not_open_through_a_proxy_hop():
    # Anything that came through a proxy (a published port) is judged like any path.
    for address in (OTHER_DEVICE[0], "203.0.113.7"):
        proxy, headers = proxied(address)
        with proxy:
            assert proxy.get("/mcp", headers=headers).status_code == 401
            assert (
                proxy.get("/mcp", headers={**headers, **basic(PASSCODE)}).status_code
                != 401
            )
    with client(OTHER_DEVICE) as unproven:
        forwarded = {"X-Forwarded-For": "127.0.0.1"}
        assert unproven.get("/mcp", headers=forwarded).status_code == 401


def test_the_machine_itself_is_open_through_the_authenticated_proxy():
    proxy, headers = proxied("127.0.0.1")
    with proxy:
        assert proxy.get("/health", headers=headers).status_code == 200
    proxy, headers = proxied("::1")
    with proxy:
        assert proxy.get("/health", headers=headers).status_code == 200


def test_another_device_through_the_authenticated_proxy_needs_the_passcode():
    proxy, headers = proxied(OTHER_DEVICE[0])
    with proxy:
        assert proxy.get("/health", headers=headers).status_code == 401
        assert (
            proxy.get("/health", headers={**headers, **basic("x")}).status_code == 401
        )
        assert (
            proxy.get("/health", headers={**headers, **basic(PASSCODE)}).status_code
            == 200
        )


def test_the_proxy_hop_is_trusted_only_with_the_right_secret():
    for secret in ("wrong", ""):
        proxy, headers = proxied("127.0.0.1", secret=secret)
        with proxy:
            assert proxy.get("/health", headers=headers).status_code == 401
    # Without any forwarded address the proxy's own address is what counts.
    with TestClient(
        create_app(passcode=PASSCODE, proxy_secret=SECRET), client=PROXY
    ) as plain:
        headers = {"X-Implicity-Proxy-Secret": SECRET}
        assert plain.get("/health", headers=headers).status_code == 401


def test_an_unset_proxy_secret_trusts_no_proxy():
    with TestClient(create_app(passcode=PASSCODE), client=PROXY) as proxy:
        headers = {"X-Implicity-Proxy-Secret": "", "X-Forwarded-For": "127.0.0.1"}
        assert proxy.get("/health", headers=headers).status_code == 401


def test_the_proxy_secret_comes_from_the_environment_and_is_never_logged(
    monkeypatch, caplog
):
    monkeypatch.setenv("IMPLICITY_PROXY_SECRET", SECRET)
    headers = {"X-Implicity-Proxy-Secret": SECRET, "X-Forwarded-For": "127.0.0.1"}
    with (
        caplog.at_level(logging.DEBUG),
        TestClient(create_app(passcode=PASSCODE), client=PROXY) as proxy,
    ):
        assert proxy.get("/health", headers=headers).status_code == 200
        proxy.get("/health", headers={**headers, "X-Implicity-Proxy-Secret": "bad"})
    assert SECRET not in caplog.text
