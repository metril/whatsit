from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request

from whatsit.auth import CurrentUser
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError, NoPlaceType, ParentNotFound, PlaceExists, TooDeep
from whatsit.schemas import Collections, Place, PlaceIn

router = APIRouter(prefix="/api/v1/collections")

CollectionId = Annotated[UUID, Path()]


@router.get("")
async def list_collections(request: Request, user: CurrentUser) -> Collections:
    found, stale = await request.app.state.memberships.list(user)
    return Collections(collections=found, stale=stale)


@router.get("/{cid}/places")
async def list_places(cid: CollectionId, request: Request, user: CurrentUser) -> list[Place]:
    memberships = request.app.state.memberships
    collection_id = str(cid)
    await memberships.require(user, collection_id)
    client = await memberships.client(user, collection_id)
    try:
        return await client.places()
    except HomeboxError as exc:
        raise await memberships.translate(user, collection_id, exc) from None


@router.post("/{cid}/places", status_code=201)
async def create_place(
    cid: CollectionId, body: PlaceIn, request: Request, user: CurrentUser
) -> Place:
    memberships = request.app.state.memberships
    collection_id = str(cid)
    await memberships.require(user, collection_id)  # first, so strangers add no locks
    try:
        # One at a time per collection, so two people adding the same place make one. Access is
        # checked inside the wait: a create that queued must not outlive a disconnect.
        async with memberships.place_lock(collection_id):
            await memberships.require(user, collection_id)
            client = await memberships.client(user, collection_id)
            return await client.create_place(body.name, body.parent_id)
    except PlaceExists as exc:
        raise ApiError(409, "place_exists", f"{exc.name} already exists there.") from None
    except NoPlaceType:
        raise ApiError(
            409,
            "no_place_type",
            "Homebox has no location type in this collection. Add one there first.",
        ) from None
    except TooDeep:
        raise ApiError(
            409,
            "too_deep",
            "Homebox shows places only 11 levels deep, so nothing can be added inside this one.",
        ) from None
    except ParentNotFound:
        raise ApiError(404, "not_found", "That place no longer exists.") from None
    except HomeboxError as exc:
        raise await memberships.translate(user, collection_id, exc) from None
