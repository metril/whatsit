import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urlencode

from authlib.integrations.starlette_client.apps import StarletteOAuth2App
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse

from whatsit import oidc, session
from whatsit.errors import ApiError
from whatsit.schemas import Me, OidcIn, SetupIn, User
from whatsit.users import LOCAL_ISSUER, SETUP_SUBJECT, get_account, upsert_user

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth")

MAX_SETUP_FAILURES = 5
TEST_TTL_S = 600
TEST_KEY = "oidc_test_id"
NEXT_KEY = "login_next"
_monotonic = time.monotonic


class SetupState:
    """The one-time code that signs in the built-in admin until OIDC is verified."""

    def __init__(self) -> None:
        raw = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
        self.code = "-".join(raw[i : i + 4] for i in range(0, 12, 4))
        self.failures = 0
        self.used = False

    @property
    def available(self) -> bool:
        return not self.used and self.failures < MAX_SETUP_FAILURES

    def attempt(self, candidate: str) -> bool:
        """Check and consume without awaiting in between, so two requests cannot both win."""
        if not self.available:
            return False
        try:
            normalized = candidate.strip().upper().encode()
        except UnicodeEncodeError:  # e.g. a lone surrogate: simply a wrong code
            self.failures += 1
            return False
        if hmac.compare_digest(normalized, self.code.encode()):
            self.used = True
            return True
        self.failures += 1
        return False


@dataclass
class PendingTest:
    expires: float
    issuer: str
    client_id: str
    client_secret: str
    admin_group: str
    client: StarletteOAuth2App
    user_id: int


def safe_next_path(value: str | None) -> str:
    """Same-origin paths only: no scheme, host, "//", backslash, or control characters."""
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    ):
        return "/"
    return value


async def _session_user(request: Request) -> User | None:
    data = request.session
    uid, exp = data.get("uid"), data.get("exp")
    if not isinstance(uid, int) or not isinstance(exp, int) or exp <= session.now():
        return None
    account = await get_account(request.app.state.db, uid)
    if account is None:
        return None
    values = request.app.state.settings.get()
    # After activation only users of the active issuer count; the setup user never does again.
    expected = values.oidc_issuer if values.oidc_active else LOCAL_ISSUER
    return account.user if account.issuer == expected else None


async def current_user(request: Request) -> User:
    user = await _session_user(request)
    if user is None:
        raise ApiError(401, "auth_required", "Sign in required")
    return user


async def admin_user(user: Annotated[User, Depends(current_user)]) -> User:
    if not user.is_admin:
        raise ApiError(403, "admin_required", "Administrator access required")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
AdminUser = Annotated[User, Depends(admin_user)]


def _sign_in(request: Request, user: User) -> None:
    # Clearing first drops login state (and any pre-login content) from the cookie.
    request.session.clear()
    request.session.update(session.payload(user.id))


def _public_url(request: Request) -> str:
    url = request.app.state.settings.get().public_url
    if not url:
        raise ApiError(422, "public_url_required", "Set the public URL before signing in with OIDC")
    return url


def _redirect_uri(request: Request) -> str:
    # From settings, never from request headers: a forged Host must not steer the callback.
    return f"{_public_url(request)}/api/v1/auth/callback"


@router.get("/me")
async def me(request: Request) -> Me:
    user = await _session_user(request)
    if user:
        return Me(state="signed_in", user=user)
    active = request.app.state.settings.get().oidc_active
    return Me(state="signed_out" if active else "setup")


@router.post("/setup")
async def setup(body: SetupIn, request: Request) -> Me:
    state: SetupState = request.app.state.setup
    if request.app.state.settings.get().oidc_active or not state.available:
        raise ApiError(
            403, "setup_unavailable", "Setup is closed. Restart the app to get a new setup code."
        )
    if not state.attempt(body.code):
        raise ApiError(401, "invalid_setup_code", "That setup code is not correct")
    user = await upsert_user(
        request.app.state.db, LOCAL_ISSUER, SETUP_SUBJECT, "Setup admin", None, True
    )
    _sign_in(request, user)
    return Me(state="signed_in", user=user)


@router.post("/logout", status_code=204)
async def logout(request: Request, _: CurrentUser) -> Response:
    request.session.clear()
    return Response(status_code=204)


def _active_client(request: Request) -> tuple[StarletteOAuth2App, Any]:
    values = request.app.state.settings.get()
    if not values.oidc_active:
        raise ApiError(409, "oidc_not_active", "OIDC sign-in is not set up")
    return (
        oidc.build_client(values.oidc_issuer, values.oidc_client_id, values.oidc_client_secret),
        values,
    )


@router.get("/login")
async def login(request: Request, next: str | None = None) -> RedirectResponse:
    # A navigation: every failure becomes a redirect the app can show, never JSON.
    if not request.app.state.settings.get().oidc_active:
        return RedirectResponse("/", status_code=302)
    client, values = _active_client(request)
    try:
        redirect_uri = _redirect_uri(request)
        request.session.pop(TEST_KEY, None)  # a leftover test must not capture this callback
        request.session[NEXT_KEY] = safe_next_path(next)
        url = await oidc.authorize_url(client, request, values.oidc_issuer, redirect_uri)
    except (oidc.OidcError, ApiError) as exc:
        return _sign_in_failed("unavailable", getattr(exc, "message", None) or str(exc))
    return RedirectResponse(url, status_code=302)


def _sign_in_failed(code: str, detail: str = "") -> RedirectResponse:
    """Sign-in is a page navigation: errors go to the app as a fixed code, never text.

    The detail (already free of codes and secrets) is kept in the server log only.
    """
    log.warning("sign-in failed (%s): %r", code, detail)  # %r: provider text cannot forge lines
    return RedirectResponse(f"/?{urlencode({'sign_in_error': code})}", status_code=302)


def _state_known(request: Request) -> bool:
    """Did this browser start the flow? Checked before using anything the provider sent."""
    state = request.query_params.get("state")
    return bool(state) and f"_state_oidc_{state}" in request.session


def _oidc_config(values: Any) -> tuple:
    return (
        values.oidc_active,
        values.oidc_issuer,
        values.oidc_client_id,
        values.oidc_client_secret,
        values.oidc_admin_group,
        values.session_secret,  # re-activating the same settings rotates this
    )


@router.get("/callback")
async def callback(request: Request) -> RedirectResponse:
    test_id = request.session.get(TEST_KEY)
    if test_id is not None:
        if not _state_known(request):  # a forged callback must not cancel the test
            return _test_result(False, "That sign-in response did not match the test in progress.")
        request.session.pop(TEST_KEY, None)
        return await _finish_test(request, test_id)
    if not request.app.state.settings.get().oidc_active:  # a navigation: never answer JSON
        return RedirectResponse("/", status_code=302)
    client, values = _active_client(request)
    if not _state_known(request):
        return _sign_in_failed("expired", "state missing or not started by this browser")
    next_path = safe_next_path(request.session.pop(NEXT_KEY, None))
    config = _oidc_config(values)
    try:
        who = await oidc.finish(
            client,
            request,
            values.oidc_issuer,
            values.oidc_client_id,
            values.oidc_client_secret,
        )
    except oidc.OidcError as exc:
        return _sign_in_failed(exc.code, str(exc))
    if _oidc_config(request.app.state.settings.get()) != config:
        return _sign_in_failed("config_changed", "sign-in settings changed during sign-in")
    is_admin = values.oidc_admin_group in (who.groups or [])
    user = await upsert_user(
        request.app.state.db, values.oidc_issuer, who.sub, who.name, who.email, is_admin
    )
    _sign_in(request, user)
    return RedirectResponse(next_path, status_code=302)


def _pending(request: Request) -> dict[str, PendingTest]:
    pending: dict[str, PendingTest] = request.app.state.oidc_tests
    now = _monotonic()
    for key in [k for k, v in pending.items() if v.expires < now]:
        del pending[key]
    return pending


@router.post("/oidc-test")
async def oidc_test(body: OidcIn, request: Request, user: AdminUser) -> dict[str, str]:
    redirect_uri = _redirect_uri(request)
    saved = request.app.state.settings.get()
    secret = body.client_secret
    # The saved secret goes only to the provider and client it was saved for.
    if not secret and (body.issuer, body.client_id) == (saved.oidc_issuer, saved.oidc_client_id):
        secret = saved.oidc_client_secret
    if not secret:
        raise ApiError(422, "validation_error", "client_secret: a client secret is required")
    client = oidc.build_client(body.issuer, body.client_id, secret)
    try:
        url = await oidc.authorize_url(client, request, body.issuer, redirect_uri)
    except oidc.OidcError as exc:
        raise ApiError(502, "oidc_unavailable", str(exc)) from None
    pending = _pending(request)
    pending.pop(request.session.get(TEST_KEY, ""), None)
    test_id = secrets.token_urlsafe(16)
    # The candidate, secret included, stays here; the cookie only carries the random id.
    pending[test_id] = PendingTest(
        _monotonic() + TEST_TTL_S,
        body.issuer,
        body.client_id,
        secret,
        body.admin_group,
        client,
        user.id,
    )
    request.session[TEST_KEY] = test_id
    return {"authorize_url": url}


def _test_result(ok: bool, message: str | None = None) -> RedirectResponse:
    query = {"oidc_test": "ok" if ok else "error"}
    if message:
        query["message"] = message[:300]
    return RedirectResponse(f"/settings?{urlencode(query)}", status_code=302)


async def _finish_test(request: Request, test_id: str) -> RedirectResponse:
    test = _pending(request).pop(test_id, None)
    if test is None:
        return _test_result(False, "The test sign-in expired. Start it again.")
    try:
        who = await oidc.finish(
            test.client, request, test.issuer, test.client_id, test.client_secret
        )
    except oidc.OidcError as exc:
        return _test_result(False, str(exc))
    if who.groups is None:
        return _test_result(
            False,
            "The provider sent no 'groups' claim, in the ID token or from userinfo. "
            "Add the groups claim for this client.",
        )
    if test.admin_group not in who.groups:
        return _test_result(False, f"You are not in the admin group '{test.admin_group}'.")
    app = request.app
    # One at a time, and re-checked right before saving: the person who started the test may
    # have lost admin, signed in as someone else, or another activation may have finished.
    async with app.state.activation_lock:
        current = await _session_user(request)
        started_under = request.scope.get("session_start_secret")
        if (
            app.state.settings.get().session_secret != started_under  # activated meanwhile
            or current is None
            or current.id != test.user_id
            or not current.is_admin
        ):
            return _test_result(False, "Your admin session changed during the test. Try again.")
        user = await upsert_user(app.state.db, test.issuer, who.sub, who.name, who.email, True)
        try:
            await app.state.settings.update_internal(
                {
                    "oidc_issuer": test.issuer,
                    "oidc_client_id": test.client_id,
                    "oidc_client_secret": test.client_secret,
                    "oidc_admin_group": test.admin_group,
                    "oidc_active": True,
                    # A new secret ends every session made before activation, the setup one too.
                    "session_secret": secrets.token_urlsafe(48),
                }
            )
        except ApiError as exc:
            return _test_result(False, exc.message)
        app.state.oidc_tests.clear()
        request.scope["session_rotation_ok"] = True
        _sign_in(request, user)
    return _test_result(True)
