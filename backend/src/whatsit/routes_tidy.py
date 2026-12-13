"""Tidy: pick items to clean up. Preview is code only; start queues the work."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request

from whatsit.auth import CurrentUser
from whatsit.homebox_client import HomeboxError
from whatsit.schemas import (
    ApproveIn,
    RevisionIn,
    Tidy,
    TidyIn,
    TidyItem,
    TidyPreview,
    TidyPreviewIn,
    UndoIn,
)
from whatsit.tidy import save, view
from whatsit.tidy.pick import preview, start

router = APIRouter(prefix="/api/v1")
Tid = Annotated[UUID, Path()]


@router.post("/collections/{cid}/tidy/preview")
async def preview_route(
    cid: Annotated[UUID, Path()], body: TidyPreviewIn, request: Request, user: CurrentUser
) -> TidyPreview:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)  # first: a stranger learns nothing
    client = await state.memberships.client(user, collection_id)
    try:
        tree = await client.places()
        items, total, capped = await preview(client, tree, body.place_id, body.inside, body.q)
    except HomeboxError as exc:
        raise await state.memberships.translate(user, collection_id, exc) from None
    return TidyPreview(items=items, total=total, capped=capped)


@router.post("/collections/{cid}/tidy", status_code=201)
async def start_route(
    cid: Annotated[UUID, Path()], body: TidyIn, request: Request, user: CurrentUser
) -> Tidy:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)
    return await start(state, user, collection_id, body)


@router.get("/collections/{cid}/tidies")
async def list_route(
    cid: Annotated[UUID, Path()], request: Request, user: CurrentUser
) -> list[Tidy]:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)
    return await view.list_tidies(state, user, collection_id)


@router.get("/tidies/{tid}")
async def tidy_route(tid: Tid, request: Request, user: CurrentUser) -> Tidy:
    return await view.tidy_view(request.app.state, user, str(tid))


@router.get("/tidies/{tid}/items/{iid}")
async def item_route(tid: Tid, iid: Tid, request: Request, user: CurrentUser) -> TidyItem:
    return await view.item_view(request.app.state, user, str(tid), str(iid), fresh=True)


@router.post("/tidies/{tid}/items/{iid}/again")
async def again_route(
    tid: Tid, iid: Tid, body: RevisionIn, request: Request, user: CurrentUser
) -> TidyItem:
    return await view.again(request.app.state, user, str(tid), str(iid), body.revision)


@router.post("/tidies/{tid}/items/{iid}/dismiss")
async def dismiss_route(
    tid: Tid, iid: Tid, body: RevisionIn, request: Request, user: CurrentUser
) -> TidyItem:
    return await view.dismiss(request.app.state, user, str(tid), str(iid), body.revision)


@router.post("/tidies/{tid}/items/{iid}/approve")
async def approve_route(
    tid: Tid, iid: Tid, body: ApproveIn, request: Request, user: CurrentUser
) -> TidyItem:
    return await save.approve(request.app.state, user, str(tid), str(iid), body)


@router.post("/tidies/{tid}/approve-sure")
async def approve_sure_route(tid: Tid, request: Request, user: CurrentUser) -> dict:
    return await save.approve_sure(request.app.state, user, str(tid))


@router.post("/tidies/{tid}/items/{iid}/undo")
async def undo_route(
    tid: Tid, iid: Tid, body: UndoIn, request: Request, user: CurrentUser
) -> TidyItem:
    return await save.undo(request.app.state, user, str(tid), str(iid), body.revision, body.anyway)


@router.post("/tidies/{tid}/items/{iid}/confirm")
async def confirm_route(
    tid: Tid, iid: Tid, body: RevisionIn, request: Request, user: CurrentUser
) -> TidyItem:
    return await save.confirm(request.app.state, user, str(tid), str(iid), body.revision)
