from typing import Any

from fastapi import APIRouter, Request, Response

from whatsit.auth import CurrentUser
from whatsit.db import Database
from whatsit.documents.choices import forget_documents
from whatsit.errors import ApiError
from whatsit.paperless_client import REFUSED
from whatsit.schemas import Conn, Connections, TestResult, TokenIn
from whatsit.services import homebox, paperless
from whatsit.settings import same_server


def refused(row: Any, service: str) -> bool:
    """The stored key was turned down: Homebox says so on the user, Paperless on its choices."""
    if service == "homebox":
        return row["homebox_rejected_at"] is not None
    return row["paperless_problem"] == REFUSED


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


async def _forget(
    db: Database, service: str, user_id: int, *, same_account: bool = False
) -> list[tuple[str, tuple[Any, ...]]]:
    """What a new key or none at all ends: the old key's refusal and what it vouched for.

    Paperless: the same account coming back keeps its choices and receipts (a token is only a way
    in), and only the old refusal is cleared; anything else ends them."""
    if service == "paperless":
        if same_account:
            return [("UPDATE document_choices SET problem = NULL WHERE user_id = ?", (user_id,))]
        return await forget_documents(db, user_id)
    return [
        ("UPDATE users SET homebox_rejected_at = NULL WHERE id = ?", (user_id,)),
        ("DELETE FROM memberships WHERE user_id = ?", (user_id,)),
    ]


@router.get("")
async def list_connections(request: Request, user: CurrentUser) -> Connections:
    values = request.app.state.settings.get()
    row = await request.app.state.db.fetchone(
        "SELECT homebox_token, homebox_account, homebox_rejected_at, "
        "paperless_token, paperless_account, (SELECT problem FROM document_choices "
        "WHERE user_id = users.id) AS paperless_problem FROM users WHERE id = ?",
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
            needs_reconnect=token is not None and row is not None and refused(row, service),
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
        db = request.app.state.db
        before = await db.fetchone(
            f"SELECT {service}_account AS a FROM users WHERE id = ?", (user.id,)
        )
        same = before is not None and before["a"] is not None and before["a"] == result.account
        await db.execute_atomic(
            [
                (
                    f"UPDATE users SET {service}_token = ?, {service}_account = ? WHERE id = ?",
                    (request.app.state.box.encrypt(body.token), result.account, user.id),
                ),
                *await _forget(db, service, user.id, same_account=same),
            ]
        )
        return True

    if not await store.run_exclusive(save):
        return TestResult(ok=False, message="The server address changed while checking. Try again.")
    if service == "homebox":
        request.app.state.saver.wake()  # drafts that waited for a working key try again
    else:
        request.app.state.documents.wake()  # checks that waited for a working token try again
    return TestResult(ok=True, message=result.message)


@router.delete("/{service}", status_code=204)
async def disconnect(service: str, request: Request, user: CurrentUser) -> Response:
    _service(service)

    async def forget() -> None:
        await request.app.state.db.execute_atomic(
            [
                (
                    f"UPDATE users SET {service}_token = NULL, {service}_account = NULL "
                    "WHERE id = ?",
                    (user.id,),
                ),
                *await _forget(request.app.state.db, service, user.id),
            ]
        )

    # Under the settings lock, so a check that is still running sees the change before it saves.
    await request.app.state.settings.run_exclusive(forget)
    return Response(status_code=204)
