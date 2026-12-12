"""Shooting sessions, their photo groups, and the one place that decides who may touch them.

A session belongs to a Homebox collection. Routes load a session only through require_session
and a photo only through require_photo, so the access rule cannot be skipped by a later route.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import Request

from whatsit.auth import CurrentUser
from whatsit.db import Database
from whatsit.errors import ApiError
from whatsit.schemas import Collection, Group, Photo, Session, SessionSummary

NOT_FOUND = ApiError(404, "not_found", "Not found")


@dataclass(frozen=True)
class SessionRow:
    id: str
    collection_id: str
    collection_name: str
    created_by: int
    created_at: str
    finished_at: str | None


@dataclass(frozen=True)
class GroupRow:
    id: str
    session_id: str
    place_id: str | None
    place_path: list[str]
    created_at: str


@dataclass(frozen=True)
class PhotoRow:
    id: str
    session_id: str
    group_id: str
    sha256: str
    bytes: int
    width: int | None
    height: int | None
    state: str
    seq: int
    taken_at: str
    uploaded_at: str
    uploaded_by: int
    deleted_at: str | None


def _session(row: Any) -> SessionRow:
    return SessionRow(
        row["id"],
        row["collection_id"],
        row["collection_name"],
        row["created_by"],
        row["created_at"],
        row["finished_at"],
    )


def _group(row: Any) -> GroupRow:
    return GroupRow(
        row["id"],
        row["session_id"],
        row["place_id"],
        json.loads(row["place_path"]),
        row["created_at"],
    )


def _photo(row: Any) -> PhotoRow:
    return PhotoRow(**{name: row[name] for name in PhotoRow.__dataclass_fields__})


async def find_session(db: Database, session_id: str) -> SessionRow | None:
    row = await db.fetchone("SELECT * FROM sessions WHERE id = ?", (session_id,))
    return _session(row) if row else None


async def find_group(db: Database, group_id: str) -> GroupRow | None:
    row = await db.fetchone("SELECT * FROM photo_groups WHERE id = ?", (group_id,))
    return _group(row) if row else None


async def find_photo(db: Database, photo_id: str) -> PhotoRow | None:
    row = await db.fetchone("SELECT * FROM photos WHERE id = ?", (photo_id,))
    return _photo(row) if row else None


async def _allow(request: Request, row: SessionRow, user: CurrentUser, upload: bool) -> None:
    """Members of the collection may use a session. Whoever started it may also upload to it when
    Homebox cannot confirm them, because refusing would risk a photo the phone is about to drop."""
    if upload and row.created_by == user.id:
        return
    await request.app.state.memberships.require(user, row.collection_id)


async def require_session(
    request: Request, session_id: UUID, user: CurrentUser, *, upload: bool = False
) -> SessionRow:
    """The only way routes load a session. Someone else's session looks like it does not exist."""
    row = await find_session(request.app.state.db, str(session_id))
    if row is None:
        raise NOT_FOUND
    await _allow(request, row, user, upload)
    return row


async def require_photo(request: Request, photo_id: UUID, user: CurrentUser) -> PhotoRow:
    """The only way routes load a photo by its own id. Deleted ones too, so they can be restored."""
    db = request.app.state.db
    photo = await find_photo(db, str(photo_id))
    if photo is None:
        raise NOT_FOUND
    row = await find_session(db, photo.session_id)
    if row is None:  # cannot happen: a foreign key holds them together
        raise NOT_FOUND
    await _allow(request, row, user, False)
    return photo


# -- what people see -----------------------------------------------------------------------------


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def order_photos(photos: list[PhotoRow]) -> list[tuple[PhotoRow, datetime]]:
    """Photos by time taken, but one person's photos never leave the order they were shot in.

    A phone clock that jumps back does not move a photo before an earlier one of the same person:
    it takes the latest time seen before it. Ties fall back to seq, then id, so the order is stable.
    """
    latest: dict[int, datetime] = {}
    effective: dict[str, datetime] = {}
    for photo in sorted(photos, key=lambda p: (p.uploaded_by, p.seq, p.id)):
        taken = max(
            _time(photo.taken_at), latest.get(photo.uploaded_by, datetime.min.replace(tzinfo=UTC))
        )
        latest[photo.uploaded_by] = effective[photo.id] = taken
    ordered = sorted(photos, key=lambda p: (effective[p.id], p.seq, p.id))
    return [(p, effective[p.id]) for p in ordered]


async def _groups(db: Database, session_id: str) -> list[Group]:
    group_rows = [
        _group(r)
        for r in await db.fetchall("SELECT * FROM photo_groups WHERE session_id = ?", (session_id,))
    ]
    photo_rows = await db.fetchall(
        "SELECT p.*, u.name AS taken_by FROM photos p JOIN users u ON u.id = p.uploaded_by "
        "WHERE p.session_id = ? AND p.deleted_at IS NULL",
        (session_id,),
    )
    names = {r["id"]: r["taken_by"] for r in photo_rows}
    by_group: dict[str, list[Photo]] = {}
    first: dict[str, tuple[datetime, int, str]] = {}
    for photo, when in order_photos([_photo(r) for r in photo_rows]):
        by_group.setdefault(photo.group_id, []).append(
            Photo(
                id=photo.id,
                group_id=photo.group_id,
                state=photo.state,  # type: ignore[arg-type]
                width=photo.width,
                height=photo.height,
                taken_at=photo.taken_at,
                taken_by=names[photo.id],
            )
        )
        first.setdefault(photo.group_id, (when, photo.seq, photo.id))
    shown = [g for g in group_rows if g.id in by_group]  # a group with no photos is not shown
    shown.sort(key=lambda g: first[g.id])
    return [
        Group(id=g.id, place_id=g.place_id, place_path=g.place_path, photos=by_group[g.id])
        for g in shown
    ]


async def _name(db: Database, user_id: int) -> str:
    row = await db.fetchone("SELECT name FROM users WHERE id = ?", (user_id,))
    return row["name"] if row else ""


async def session_view(db: Database, row: SessionRow) -> Session:
    return Session(
        id=row.id,
        collection=Collection(id=row.collection_id, name=row.collection_name),
        created_by=await _name(db, row.created_by),
        created_at=row.created_at,
        finished=row.finished_at is not None,
        groups=await _groups(db, row.id),
    )


async def group_view(db: Database, row: GroupRow) -> Group:
    for group in await _groups(db, row.session_id):
        if group.id == row.id:
            return group
    return Group(id=row.id, place_id=row.place_id, place_path=row.place_path, photos=[])


async def summaries(db: Database, collection_id: str) -> list[SessionSummary]:
    rows = await db.fetchall(
        "SELECT s.id, s.created_at, s.finished_at, u.name AS created_by, "
        "(SELECT COUNT(*) FROM photos p WHERE p.session_id = s.id AND p.deleted_at IS NULL) "
        "AS photo_count, "
        "(SELECT p.id FROM photos p WHERE p.session_id = s.id AND p.deleted_at IS NULL "
        "AND p.state = 'ready' ORDER BY p.uploaded_at, p.id LIMIT 1) AS cover "
        "FROM sessions s JOIN users u ON u.id = s.created_by WHERE s.collection_id = ? "
        "ORDER BY s.created_at DESC, s.id",
        (collection_id,),
    )
    return [
        SessionSummary(
            id=r["id"],
            created_by=r["created_by"],
            created_at=r["created_at"],
            finished=r["finished_at"] is not None,
            photo_count=r["photo_count"],
            cover_photo_id=r["cover"],
        )
        for r in rows
    ]
