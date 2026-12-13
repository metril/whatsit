"""Scan a label: the codes in one picture, and the Homebox place or item a link on it names.

Nothing is stored. The picture is read and dropped.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel

from whatsit.auth import CurrentUser
from whatsit.codes import homebox_link, read_codes
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxError, HomeboxNotFound, _is_place, find
from whatsit.recognise.rules import clean_text
from whatsit.schemas import ItemHit, Place

router = APIRouter(prefix="/api/v1/collections")

MAX_SCAN_BYTES = 10 * 1024 * 1024


class Scan(BaseModel):
    codes: list[str]
    place: Place | None
    item: ItemHit | None


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isascii() and declared.isdigit() and int(declared) > MAX_SCAN_BYTES:
        raise ApiError(413, "picture_too_large", "That picture is over 10 MB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_SCAN_BYTES:
            raise ApiError(413, "picture_too_large", "That picture is over 10 MB.")
    return bytes(data)


async def _resolve(
    client: HomeboxClient, kind: str, ident: str, homebox_url: str
) -> tuple[Place | None, ItemHit | None]:
    """The place or item a link names; (None, None) when Homebox has no such thing."""
    try:
        if kind == "asset":
            row = await client.by_asset(ident)
            found = row.get("id") if row else None
            if not isinstance(found, str):
                return None, None
            ident = found
        tree = await client.places()
        hit = find(tree, ident)
        if hit is not None:
            return hit[0], None
        row = await client.item(ident)
    except HomeboxNotFound:
        return None, None
    name = clean_text(str(row.get("name") or ""), 255)
    if _is_place(row):
        return Place(id=ident, name=name, children=[]), None
    place = ""
    for key in ("parent", "location"):
        near = row.get(key)
        if isinstance(near, dict) and isinstance(near.get("name"), str):
            place = clean_text(near["name"], 255)
            break
    return None, ItemHit(
        id=ident, name=name, place=place, url=f"{homebox_url.rstrip('/')}/item/{ident}"
    )


@router.post("/{cid}/scan")
async def scan(cid: Annotated[UUID, Path()], request: Request, user: CurrentUser) -> Scan:
    memberships = request.app.state.memberships
    collection_id = str(cid)
    await memberships.require(user, collection_id)  # first: a stranger learns nothing
    data = await _body(request)
    found = await request.app.state.photos.thread(read_codes, data)
    texts = [c.text for c in found]
    homebox_url = request.app.state.settings.get().homebox_url
    link = next((m for t in texts if homebox_url and (m := homebox_link(t, homebox_url))), None)
    if link is None or homebox_url is None:
        return Scan(codes=texts, place=None, item=None)
    client = await memberships.client(user, collection_id)
    try:
        place, item = await _resolve(client, link[0], link[1], homebox_url)
    except HomeboxError as exc:
        raise await memberships.translate(user, collection_id, exc) from None
    return Scan(codes=texts, place=place, item=item)
