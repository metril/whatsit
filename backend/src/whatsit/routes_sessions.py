import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AfterValidator, BaseModel, ValidationError
from starlette.requests import ClientDisconnect

from whatsit.auth import CurrentUser
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.photos import MAX_BYTES, NewPhoto
from whatsit.schemas import (
    AiModeIn,
    Collection,
    FinishIn,
    Group,
    GroupIn,
    Receipt,
    Session,
    SessionIn,
    SessionSummary,
    User,
)
from whatsit.sessions import (
    NOT_FOUND,
    blind_group,
    can_read,
    find_group,
    find_photo,
    find_session,
    group_view,
    require_photo,
    require_session,
    session_view,
    summaries,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


async def _touch(request: Request, group_id: str) -> None:
    """Tell the reader its photos may have changed. Never fails the request: it looks again."""
    try:
        await request.app.state.jobs.touch(group_id)
    except Exception as exc:
        log.warning("could not queue a reading: %s", type(exc).__name__)


async def sign_in_meant(request: Request, user: CurrentUser) -> User:
    """The phone names whose photos it is sending. If the cookie now belongs to someone else
    (another tab signed in), nothing is read or written: the photos stay on the phone."""
    claimed = request.headers.get("x-whatsit-user")
    if claimed is not None and claimed != str(user.id):  # as text: a huge number is no work
        raise ApiError(409, "wrong_person", "Someone else is signed in now. Nothing was sent.")
    return user


UploadUser = Annotated[User, Depends(sign_in_meant)]


def _after_sign_in[M: BaseModel](model: type[M]) -> Callable[..., Awaitable[M]]:
    """The JSON body, read only once `sign_in_meant` has passed: FastAPI reads a plain body
    parameter first, so a wrong person would wait for it (and get 422 for a bad one)."""

    async def read(request: Request, _user: UploadUser) -> M:
        try:
            return model.model_validate_json(await request.body())
        except ValidationError as e:
            raise RequestValidationError(e.errors()) from None

    return read


SessionBody = Annotated[SessionIn, Depends(_after_sign_in(SessionIn))]
GroupBody = Annotated[GroupIn, Depends(_after_sign_in(GroupIn))]


EARLIEST = datetime(1970, 1, 1, tzinfo=UTC)
LATEST = datetime(2100, 1, 1, tzinfo=UTC)
IDLE_S = 30.0  # a phone that sends nothing for this long has gone: the upload is dropped


def _stamp(when: datetime) -> str:
    return when.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _taken_at(value: str) -> str:
    """A phone's clock can say anything. What is kept is a plain UTC time between 1970 and 2100,
    always written the same way, so that one odd photo can never break reading the session."""
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("must be a date and time such as 2026-12-12T10:00:00Z") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    try:
        when = when.astimezone(UTC)
    except (OverflowError, ValueError):  # an offset that pushes it past year 1 or 9999
        when = EARLIEST if when.year < 1970 else LATEST
    return _stamp(min(max(when, EARLIEST), LATEST))


TakenAt = Annotated[str, AfterValidator(_taken_at)]
Seq = Annotated[int, Query(ge=0, le=2**53)]  # what a browser can count exactly


async def _json(model: Session) -> Response:
    """Encoded off the event loop too: a session can be thousands of photos."""
    return Response(await asyncio.to_thread(model.model_dump_json), media_type="application/json")


@router.get("/sessions")
async def list_sessions(
    collection: Annotated[UUID, Query()], request: Request, user: CurrentUser
) -> list[SessionSummary]:
    await request.app.state.memberships.require(user, str(collection))
    return await summaries(request.app.state.db, str(collection))


@router.put("/sessions/{sid}")
async def put_session(sid: UUID, body: SessionBody, request: Request, user: UploadUser) -> Response:
    db = request.app.state.db
    row = await find_session(db, str(sid))
    if row is None:
        # Starting a session needs Homebox to confirm the person; carrying on with one does not.
        collection = await request.app.state.memberships.require(user, body.collection_id)
        await db.execute(
            "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at, "
            "ai_mode) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (
                str(sid),
                collection.id,
                collection.name,
                user.id,
                utcnow(),
                request.app.state.settings.get().ai_mode,
            ),
        )
        row = await find_session(db, str(sid))
    if row is None or row.created_by != user.id:
        raise NOT_FOUND  # someone else's session looks like it does not exist
    if row.collection_id != body.collection_id:
        raise ApiError(409, "session_conflict", "That session belongs to another collection.")
    if not await can_read(request, row, user):
        return await _json(
            Session(  # the phone is told its session exists, and nothing that is in it
                id=row.id,
                collection=Collection(id=row.collection_id, name=row.collection_name),
                created_by="",
                created_at=row.created_at,
                finished=row.finished_at is not None,
                groups=[],
                ai_mode=row.ai_mode,
            )
        )
    return await _json(await session_view(db, row))


@router.get("/sessions/{sid}")
async def get_session(sid: UUID, request: Request, user: CurrentUser) -> Response:
    row = await require_session(request, sid, user)
    return await _json(await session_view(request.app.state.db, row))


@router.patch("/sessions/{sid}")
async def patch_session(sid: UUID, body: FinishIn, request: Request, user: CurrentUser) -> Response:
    row = await require_session(request, sid, user)
    db = request.app.state.db
    if body.finished and row.finished_at is None:
        await db.execute("UPDATE sessions SET finished_at = ? WHERE id = ?", (utcnow(), row.id))
    elif not body.finished:
        await db.execute("UPDATE sessions SET finished_at = NULL WHERE id = ?", (row.id,))
    request.app.state.jobs.wake()  # Finish releases what a batch shoot held
    return await _json(await session_view(db, (await find_session(db, row.id)) or row))


@router.put("/sessions/{sid}/ai-mode")
async def put_ai_mode(sid: UUID, body: AiModeIn, request: Request, user: CurrentUser) -> Response:
    """Read this shoot's photos as they come (continuous) or hold them until Finish or Read now
    (batch). Going back to continuous releases what was held."""
    row = await require_session(request, sid, user)
    db = request.app.state.db
    await db.execute("UPDATE sessions SET ai_mode = ? WHERE id = ?", (body.mode, row.id))
    request.app.state.jobs.wake()
    return await _json(await session_view(db, (await find_session(db, row.id)) or row))


@router.put("/sessions/{sid}/groups/{gid}")
async def put_group(
    sid: UUID, gid: UUID, body: GroupBody, request: Request, user: UploadUser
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
    if not await can_read(request, row, user):
        return blind_group(group, body.place_id, body.place_path)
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
    statements = [
        (
            "UPDATE photo_groups SET place_id = ?, place_path = ? WHERE id = ?",
            (body.place_id, json.dumps(body.place_path), group.id),
        )
    ]
    if body.place_id != group.place_id:
        statements.append(
            (  # an approval, or a failed save, was for the old place
                "UPDATE drafts SET state = 'ready', approved_by = NULL, approved_at = NULL, "
                "approved_how = NULL, problem = NULL, revision = revision + 1, touched_at = ? "
                "WHERE group_id = ? AND state IN ('approved', 'save_failed')",
                (utcnow(), group.id),
            )
        )
    await db.execute_atomic(statements)
    return await group_view(db, (await find_group(db, group.id)) or group)


async def _body(request: Request) -> AsyncIterator[bytes]:
    chunks = request.stream().__aiter__()
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), IDLE_S)
            except StopAsyncIteration:
                return
            yield chunk
    except (ClientDisconnect, TimeoutError):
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
    user: UploadUser,
    replaces: Annotated[UUID | None, Query()] = None,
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
    old = None
    if replaces is not None and have is None:  # a repeat of a kept retake is not checked again
        old = await find_photo(db, str(replaces))
        if (
            old is None
            or old.session_id != row.id
            or old.group_id != owner.id
            or old.deleted_at is not None
            or old.purged_at is not None
            or old.id == str(pid)
        ):
            raise ApiError(422, "bad_replaces", "Retake a photo of this group that is still there.")
    new = NewPhoto(
        str(pid), row.id, owner.id, seq, taken_at, user.id, length, None if old is None else old.id
    )
    receipt, created = await request.app.state.photos.keep(new, _body(request))
    request.app.state.pictures.wake()
    if old is not None and created:
        await _touch(request, owner.id)
    response.status_code = 201 if created else 200
    return receipt


@router.delete("/photos/{pid}", status_code=204)
async def delete_photo(pid: UUID, request: Request, user: CurrentUser) -> Response:
    photo = await require_photo(request, pid, user)
    await request.app.state.db.execute(
        "UPDATE photos SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
        (utcnow(), photo.id),
    )
    await _touch(request, photo.group_id)
    return Response(status_code=204)


@router.delete("/sessions/{sid}", status_code=204)
async def delete_session(sid: UUID, request: Request, user: CurrentUser) -> Response:
    """Remove every photo of a shoot the way removing one photo does: it leaves the sheet and Home,
    nothing of it is saved afterwards, and Homebox is never touched. A late photo brings it back."""
    row = await require_session(request, sid, user)
    db = request.app.state.db
    busy = ApiError(409, "shoot_busy", "Something is being saved. Try again in a moment.")
    if await db.fetchone(
        "SELECT 1 FROM drafts WHERE session_id = ? "
        "AND (state = 'saving' OR undoing_at IS NOT NULL)",
        (row.id,),
    ):
        raise busy
    # One statement: it removes nothing if a save was claimed a moment ago.
    await db.execute(
        "UPDATE photos SET deleted_at = ? WHERE session_id = ? AND deleted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM drafts d WHERE d.session_id = ? "
        "AND (d.state = 'saving' OR d.undoing_at IS NOT NULL))",
        (utcnow(), row.id, row.id),
    )
    if await db.fetchone(
        "SELECT 1 FROM photos WHERE session_id = ? AND deleted_at IS NULL "
        "AND EXISTS (SELECT 1 FROM drafts d WHERE d.session_id = ? "
        "AND (d.state = 'saving' OR d.undoing_at IS NOT NULL))",
        (row.id, row.id),
    ):
        raise busy
    await db.execute("UPDATE sessions SET deleted_at = ? WHERE id = ?", (utcnow(), row.id))
    for g in await db.fetchall("SELECT id FROM photo_groups WHERE session_id = ?", (row.id,)):
        await _touch(request, g["id"])  # queued readings are superseded
    return Response(status_code=204)


def _removed(photo) -> ApiError:
    if photo.deleted_at is not None:  # never saved to Homebox because of this deletion
        return ApiError(410, "photo_removed", "Removed some days after it was deleted.")
    return ApiError(410, "photo_removed", "Removed after saving. Homebox has a copy.")


@router.post("/photos/{pid}/restore", status_code=204)
async def restore_photo(pid: UUID, request: Request, user: CurrentUser) -> Response:
    photo = await require_photo(request, pid, user)
    if photo.purged_at is not None:
        raise _removed(photo)
    await request.app.state.db.execute(
        "UPDATE photos SET deleted_at = NULL WHERE id = ?", (photo.id,)
    )
    await _touch(request, photo.group_id)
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
    if photo.purged_at is not None:
        raise _removed(photo)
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
    # Never kept without asking: the browser asks every time, and the answer "unchanged" is only
    # given here, after the access check above, so ending someone's access ends their pictures.
    tag = '"' + hashlib.sha256(data).hexdigest() + '"'
    headers = {
        "Cache-Control": "private, no-cache",
        "ETag": tag,
        "X-Content-Type-Options": "nosniff",
    }
    offered = {
        t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")
    }
    if tag in offered or "*" in offered:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="image/jpeg", headers=headers)
