"""Tidy: pick items to clean up. Preview is code only; start queues the work."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request

from whatsit.auth import CurrentUser
from whatsit.homebox_client import HomeboxError
from whatsit.schemas import Tidy, TidyIn, TidyPreview, TidyPreviewIn
from whatsit.tidy.pick import preview, start

router = APIRouter(prefix="/api/v1/collections")


@router.post("/{cid}/tidy/preview")
async def preview_route(
    cid: Annotated[UUID, Path()], body: TidyPreviewIn, request: Request, user: CurrentUser
) -> TidyPreview:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)  # first: a stranger learns nothing
    client = await state.memberships.client(user, collection_id)
    try:
        tree = await client.places()
        items, total = await preview(client, tree, body.place_id, body.inside, body.q)
    except HomeboxError as exc:
        raise await state.memberships.translate(user, collection_id, exc) from None
    return TidyPreview(items=items, total=total)


@router.post("/{cid}/tidy", status_code=201)
async def start_route(
    cid: Annotated[UUID, Path()], body: TidyIn, request: Request, user: CurrentUser
) -> Tidy:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)
    return await start(state, user, collection_id, body)
