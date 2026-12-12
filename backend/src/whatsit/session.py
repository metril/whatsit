import base64
import json
import time
from typing import Any

from itsdangerous import BadSignature, TimestampSigner
from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE = "whatsit_session"
MAX_AGE = 12 * 3600


def now() -> int:
    return int(time.time())


def payload(user_id: int) -> dict[str, int]:
    """All a signed-in session holds; the user row is read again on every request."""
    return {"uid": user_id, "exp": now() + MAX_AGE}


def sign(secret: str, data: dict[str, Any]) -> str:
    raw = base64.b64encode(json.dumps(data).encode())
    return TimestampSigner(secret).sign(raw).decode()


def unsign(secret: str, cookie: str) -> dict[str, Any] | None:
    try:
        raw = TimestampSigner(secret).unsign(cookie, max_age=MAX_AGE)
        data = json.loads(base64.b64decode(raw))
    except (BadSignature, ValueError):
        return None
    return data if isinstance(data, dict) else None


class SessionMiddleware:
    """Signed-cookie session whose secret is read from settings on every request.

    Starlette's own middleware fixes the key at startup. Here the secret changes when OIDC is
    activated or reset, and the response to that very request must already use the new one.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _settings(scope: Scope) -> Any | None:
        store = getattr(scope["app"].state, "settings", None)
        return store.get() if store else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        values = self._settings(scope)
        incoming = HTTPConnection(scope).cookies.get(COOKIE)
        session = (
            unsign(values.session_secret, incoming) if incoming and values is not None else None
        )
        scope["session"] = session or {}
        start_secret = values.session_secret if values is not None else None
        scope["session_start_secret"] = start_secret
        before = json.dumps(scope["session"], sort_keys=True)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                self._write_cookie(scope, message, incoming, before, start_secret)
            await send(message)

        await self.app(scope, receive, send_wrapper)

    def _write_cookie(
        self, scope: Scope, message: Message, incoming: str | None, before: str, start_secret
    ):
        current = scope["session"]
        values = self._settings(scope)
        if values is None or not values.session_secret:
            return
        # The secret changed while this request ran (someone activated sign-in). Its session was
        # read under the old secret, so it must not be re-signed with the new one; only the
        # request that did the activation may.
        if values.session_secret != start_secret and not scope.get("session_rotation_ok"):
            return
        if json.dumps(current, sort_keys=True) == before and (current or not incoming):
            return
        attrs = "path=/; HttpOnly; SameSite=Lax"
        if (values.public_url or "").startswith("https://"):
            attrs += "; Secure"
        if current:
            cookie = f"{COOKIE}={sign(values.session_secret, current)}; Max-Age={MAX_AGE}; {attrs}"
        else:
            cookie = f"{COOKIE}=null; Max-Age=0; {attrs}"
        MutableHeaders(scope=message).append("set-cookie", cookie)
