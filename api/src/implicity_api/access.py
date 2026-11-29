import base64
import binascii
import hmac
import ipaddress

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# Hermes reaches the tool server directly over the stack's internal network (ADR 0030).
# A request that came through a proxy, as a published port's traffic does, is judged as
# any other is.
OPEN_PATHS = ("/mcp",)


def _loopback(host: str | None) -> bool:
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def _header(scope: Scope, wanted: bytes) -> str | None:
    values = [v.decode("latin-1") for n, v in scope["headers"] if n == wanted]
    return ", ".join(values) if values else None


def _from_this_machine(scope: Scope, proxy_secret: str | None) -> bool:
    forwarded = _header(scope, b"x-forwarded-for")
    if forwarded is None:
        client = scope.get("client")
        return bool(client) and _loopback(client[0])
    # A proxy names the real caller. It is believed only when it proves who it is.
    given = _header(scope, b"x-implicity-proxy-secret") or ""
    if not proxy_secret or not hmac.compare_digest(
        given.encode(), proxy_secret.encode()
    ):
        return False
    return _loopback(forwarded.split(",")[-1].strip())


def _passcode_given(scope: Scope, passcode: str) -> bool:
    for name, value in scope["headers"]:
        if name != b"authorization":
            continue
        kind, _, token = value.decode("latin-1").partition(" ")
        if kind.lower() != "basic":
            return False
        try:
            _, _, given = base64.b64decode(token, validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return False
        return hmac.compare_digest(given.encode(), passcode.encode())
    return False


class RequireDevicePasscode:
    """Open from this machine; other devices send the passcode as the Basic password."""

    def __init__(
        self, app: ASGIApp, passcode: str | None, proxy_secret: str | None = None
    ):
        self.app = app
        self.passcode = passcode
        self.proxy_secret = proxy_secret

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or _from_this_machine(
            scope, self.proxy_secret
        ):
            return await self.app(scope, receive, send)
        direct = _header(scope, b"x-forwarded-for") is None
        if (direct and scope["path"].startswith(OPEN_PATHS)) or (
            self.passcode and _passcode_given(scope, self.passcode)
        ):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        response = PlainTextResponse(
            "A passcode is required from this device.",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Implicity"'},
        )
        await response(scope, receive, send)
