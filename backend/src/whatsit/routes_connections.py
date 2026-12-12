from typing import Any

from fastapi import APIRouter, Request, Response

from whatsit.auth import CurrentUser
from whatsit.errors import ApiError
from whatsit.schemas import Conn, Connections, TestResult, TokenIn
from whatsit.services import homebox, paperless
from whatsit.settings import same_server

router = APIRouter(prefix="/api/v1/me/connections")

# service -> (settings field for its address, check function); also fixes the column names used
# in SQL below, so nothing from a request is ever put into a statement.
SERVICES = {
    "homebox": ("homebox_url", homebox.check),
    "paperless": ("paperless_url", paperless.check),
}


def _service(name: str) -> tuple[str, Any]:
    if name not in SERVICES:
        raise ApiError(404, "not_found", "Not found")
    return SERVICES[name]


@router.get("")
async def list_connections(request: Request, user: CurrentUser) -> Connections:
    values = request.app.state.settings.get()
    row = await request.app.state.db.fetchone(
        "SELECT homebox_token, homebox_account, paperless_token, paperless_account "
        "FROM users WHERE id = ?",
        (user.id,),
    )

    def conn(service: str) -> Conn:
        url_field, _ = SERVICES[service]
        token = row[f"{service}_token"] if row else None
        # server_configured only says an admin set the address; the address stays admin-only.
        return Conn(
            server_configured=bool(getattr(values, url_field)),
            connected=token is not None,
            account=row[f"{service}_account"] if token is not None and row else None,
        )

    return Connections(homebox=conn("homebox"), paperless=conn("paperless"))


@router.put("/{service}", response_model_exclude_none=True)
async def connect(service: str, body: TokenIn, request: Request, user: CurrentUser) -> TestResult:
    url_field, check = _service(service)
    store = request.app.state.settings
    if not store.get().oidc_active:
        # The setup admin disappears when sign-in is activated, and so would the connection.
        raise ApiError(
            409, "sign_in_not_set_up", "Set up sign-in first, then connect your own account."
        )
    url = getattr(store.get(), url_field)
    if not url:
        raise ApiError(409, "server_not_configured", "An administrator has not set this server yet")
    result = await check(url, body.token)
    if not result.ok:
        return TestResult(ok=False, message=result.message)  # a working connection stays as is

    async def save() -> bool:
        # The address may have changed while we were checking: the token was verified
        # against a different server, so it must not be saved for this one.
        if not same_server(getattr(store.get(), url_field), url):
            return False
        await request.app.state.db.execute(
            f"UPDATE users SET {service}_token = ?, {service}_account = ? WHERE id = ?",
            (request.app.state.box.encrypt(body.token), result.account, user.id),
        )
        return True

    if not await store.run_exclusive(save):
        return TestResult(ok=False, message="The server address changed while checking. Try again.")
    return TestResult(ok=True, message=result.message)


@router.delete("/{service}", status_code=204)
async def disconnect(service: str, request: Request, user: CurrentUser) -> Response:
    _service(service)
    await request.app.state.db.execute(
        f"UPDATE users SET {service}_token = NULL, {service}_account = NULL WHERE id = ?",
        (user.id,),
    )
    return Response(status_code=204)
