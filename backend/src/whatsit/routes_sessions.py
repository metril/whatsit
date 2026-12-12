import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AfterValidator
from starlette.requests import ClientDisconnect

from whatsit.auth import CurrentUser
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.photos import MAX_BYTES, NewPhoto
from whatsit.schemas import (
    FinishIn,
    Group,
    GroupIn,
    Receipt,
    Session,
    SessionIn,
    SessionSummary,
)
from whatsit.sessions import (
    NOT_FOUND,
    find_group,
    find_photo,
    find_session,
    group_view,
    require_photo,
    require_session,
    session_view,
    summaries,
)

router = APIRouter(prefix="/api/v1")


def _taken_at(value: str) -> str:
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("must be a date and time such as 2026-12-12T10:00:00Z") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


TakenAt = Annotated[str, AfterValidator(_taken_at)]
Seq = Annotated[int, Query(ge=0, le=2**53)]  # what a browser can count exactly


@router.get("/sessions")
async def list_sessions(
    collection: Annotated[UUID, Query()], request: Request, user: CurrentUser
) -> list[SessionSummary]:
    await request.app.state.memberships.require(user, str(collection))
    return await summaries(request.app.state.db, str(collection))


@router.put("/sessions/{sid}")
async def put_session(sid: UUID, body: SessionIn, request: Request, user: CurrentUser) -> Session:
    db = request.app.state.db
    row = await find_session(db, str(sid))
    if row is None:
        # Starting a session needs Homebox to confirm the person; carrying on with one does not.
        collection = await request.app.state.memberships.require(user, body.collection_id)
        await db.execute(
            "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (str(sid), collection.id, collection.name, user.id, utcnow()),
        )
        row = await find_session(db, str(sid))
    if row is None or row.created_by != user.id:
        raise NOT_FOUND  # someone else's session looks like it does not exist
    if row.collection_id != body.collection_id:
        raise ApiError(409, "session_conflict", "That session belongs to another collection.")
    return await session_view(db, row)


@router.get("/sessions/{sid}")
async def get_session(sid: UUID, request: Request, user: CurrentUser) -> Session:
    row = await require_session(request, sid, user)
    return await session_view(request.app.state.db, row)


@router.patch("/sessions/{sid}")
async def patch_session(sid: UUID, body: FinishIn, request: Request, user: CurrentUser) -> Session:
    row = await require_session(request, sid, user)
    db = request.app.state.db
    if body.finished and row.finished_at is None:
        await db.execute("UPDATE sessions SET finished_at = ? WHERE id = ?", (utcnow(), row.id))
    elif not body.finished:
        await db.execute("UPDATE sessions SET finished_at = NULL WHERE id = ?", (row.id,))
    return await session_view(db, (await find_session(db, row.id)) or row)


@router.put("/sessions/{sid}/groups/{gid}")
async def put_group(
    sid: UUID, gid: UUID, body: GroupIn, request: Request, user: CurrentUser
) -> Group:
    """Creates the group. One that exists is left as it is, so a late retry from the phone cannot
    undo a move made on the desktop."""
    row = await require_session(request, sid, user, upload=True)
    db = request.app.state.db
    await db.execute(
        "INSERT INTO photo_groups (id, session_id, place_id, place_path, created_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
        (str(gid), row.id, body.place_id, json.dumps(body.place_path), utcnow()),
    )
    group = await find_group(db, str(gid))
    if group is None or group.session_id != row.id:
        raise NOT_FOUND
    return await group_view(db, group)


@router.patch("/sessions/{sid}/groups/{gid}")
async def patch_group(
    sid: UUID, gid: UUID, body: GroupIn, request: Request, user: CurrentUser
) -> Group:
    row = await require_session(request, sid, user)
    db = request.app.state.db
    group = await find_group(db, str(gid))
    if group is None or group.session_id != row.id:
        raise NOT_FOUND
    await db.execute(
        "UPDATE photo_groups SET place_id = ?, place_path = ? WHERE id = ?",
        (body.place_id, json.dumps(body.place_path), group.id),
    )
    return await group_view(db, (await find_group(db, group.id)) or group)


async def _body(request: Request) -> AsyncIterator[bytes]:
    try:
        async for chunk in request.stream():
            yield chunk
    except ClientDisconnect:
        raise ApiError(400, "upload_incomplete", "The photo did not arrive in full.") from None


def _declared_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    if value is None:
        return None
    if not value.isascii() or not value.isdigit():
        raise ApiError(400, "bad_length", "The upload has a bad Content-Length.")
    return int(value)


@router.put("/sessions/{sid}/photos/{pid}", status_code=201)
async def put_photo(
    sid: UUID,
    pid: UUID,
    group: Annotated[UUID, Query()],
    taken_at: Annotated[TakenAt, Query()],
    seq: Seq,
    request: Request,
    response: Response,
    user: CurrentUser,
) -> Receipt:
    row = await require_session(request, sid, user, upload=True)
    db = request.app.state.db
    owner = await find_group(db, str(group))
    if owner is None:
        raise ApiError(409, "group_missing", "Create the photo's group first.")
    if owner.session_id != row.id:
        raise NOT_FOUND
    have = await find_photo(db, str(pid))
    if have is not None and have.session_id != row.id:
        raise NOT_FOUND
    length = _declared_length(request)
    if length is not None and length > MAX_BYTES:
        raise ApiError(413, "photo_too_large", "That photo is over 50 MB.")
    new = NewPhoto(str(pid), row.id, owner.id, seq, taken_at, user.id, length)
    receipt, created = await request.app.state.photos.keep(new, _body(request))
    request.app.state.pictures.wake()
    response.status_code = 201 if created else 200
    return receipt


@router.delete("/photos/{pid}", status_code=204)
async def delete_photo(pid: UUID, request: Request, user: CurrentUser) -> Response:
    photo = await require_photo(request, pid, user)
    await request.app.state.db.execute(
        "UPDATE photos SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
        (utcnow(), photo.id),
    )
    return Response(status_code=204)


@router.post("/photos/{pid}/restore", status_code=204)
async def restore_photo(pid: UUID, request: Request, user: CurrentUser) -> Response:
    photo = await require_photo(request, pid, user)
    await request.app.state.db.execute(
        "UPDATE photos SET deleted_at = NULL WHERE id = ?", (photo.id,)
    )
    return Response(status_code=204)


@router.get("/photos/{pid}/image")
async def photo_image(
    pid: UUID,
    request: Request,
    user: CurrentUser,
    size: Annotated[Literal["thumb", "view"], Query()] = "view",
) -> Response:
    """Only the re-encoded pictures are ever sent. There is no route to an original."""
    photo = await require_photo(request, pid, user)
    if photo.deleted_at is not None or photo.state != "ready":
        raise NOT_FOUND
    data = await request.app.state.photos.read_picture(photo, size)
    if data is None:
        # The picture went missing (a restore from backup, a disk problem): make it again.
        await request.app.state.db.execute(
            "UPDATE photos SET state = 'stored' WHERE id = ? AND state = 'ready'", (photo.id,)
        )
        request.app.state.pictures.wake()
        raise NOT_FOUND
    return Response(
        data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
