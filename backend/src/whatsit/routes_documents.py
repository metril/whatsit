"""Documents from Paperless. Everything here is private to the signed-in person."""

from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from whatsit import drafts
from whatsit.auth import CurrentUser
from whatsit.documents import receipts, save
from whatsit.documents.choices import get_choices, paperless_for, set_choices
from whatsit.documents.schema import ApproveIn, Choices, ChoicesIn, LineIn, Receipt, ReceiptList
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError
from whatsit.paperless_client import (
    REFUSED,
    PaperlessError,
    PaperlessGone,
    PaperlessRefused,
)
from whatsit.schemas import ItemHit, RevisionIn

router = APIRouter(prefix="/api/v1/documents")

Rid = Annotated[str, Path(max_length=64)]
Lnid = Annotated[str, Path(max_length=64)]


@router.get("/choices")
async def read_choices(request: Request, user: CurrentUser) -> Choices:
    return await get_choices(request.app.state, user)


@router.put("/choices")
async def write_choices(body: ChoicesIn, request: Request, user: CurrentUser) -> Choices:
    return await set_choices(request.app.state, user, body)


@router.post("/check", status_code=202)
async def check_now(request: Request, user: CurrentUser) -> JSONResponse:
    await request.app.state.documents.check_now(user)
    return JSONResponse({"checking": True}, status_code=202)


@router.get("")
async def list_receipts(request: Request, user: CurrentUser) -> ReceiptList:
    return await receipts.receipt_list(request.app.state, user)


@router.get("/{rid}")
async def read_receipt(rid: Rid, request: Request, user: CurrentUser) -> Receipt:
    return await receipts.receipt_view(request.app.state, user, rid, fresh=True)


@router.get("/{rid}/thumb")
async def thumb(rid: Rid, request: Request, user: CurrentUser) -> Response:
    state = request.app.state
    row = await receipts.own_receipt(state.db, user, rid)
    client = await paperless_for(state, user.id)
    if client is None:
        raise ApiError(409, "not_connected", "Connect Paperless under Connections first.")
    try:
        body, kind = await client.thumb(row["doc_id"])
    except PaperlessRefused:
        raise ApiError(409, "needs_reconnect", REFUSED) from None
    except PaperlessGone:
        raise ApiError(404, "not_found", "Not found") from None
    except PaperlessError:
        raise ApiError(
            503, "paperless_unavailable", "Paperless can't be reached just now."
        ) from None
    return Response(body, media_type=kind, headers={"Cache-Control": "private, max-age=300"})


@router.get("/{rid}/items")
async def receipt_items(
    rid: Rid, request: Request, user: CurrentUser, q: str = Query(min_length=1, max_length=100)
) -> list[ItemHit]:
    """For choosing a line's item: a search of the receipt's collection."""
    state = request.app.state
    row = await receipts.own_receipt(state.db, user, rid)
    collection = row["collection_id"]
    await state.memberships.require(user, collection)
    client = await state.memberships.client(user, collection)
    try:
        return await drafts.find_items(client, q, homebox_url=state.settings.get().homebox_url)
    except HomeboxError as exc:
        raise await state.memberships.translate(user, collection, exc) from None


@router.put("/{rid}/lines/{lnid}")
async def change_line(
    rid: Rid, lnid: Lnid, body: LineIn, request: Request, user: CurrentUser
) -> Receipt:
    return await receipts.change_line(
        request.app.state, user, rid, lnid, body.revision, body.item_id, list(body.replace)
    )


@router.post("/{rid}/dismiss")
async def dismiss_receipt(
    rid: Rid, body: RevisionIn, request: Request, user: CurrentUser
) -> Receipt:
    return await receipts.dismiss(request.app.state, user, rid, body.revision)


@router.post("/{rid}/retry", status_code=202)
async def retry_receipt(rid: Rid, request: Request, user: CurrentUser) -> Receipt:
    state = request.app.state
    row = await receipts.own_receipt(state.db, user, rid)
    if row["approved_at"] is not None and row["state"] in ("failed", "saving"):
        return await save.retry_save(state, user, rid)
    return await receipts.retry(state, user, rid)


@router.post("/{rid}/approve")
async def approve_receipt(
    rid: Rid, body: ApproveIn, request: Request, user: CurrentUser
) -> Receipt:
    """The one press that lets a receipt reach Homebox; the same `request_id` saves once."""
    return await save.approve(request.app.state, user, rid, body.revision, body.request_id)
