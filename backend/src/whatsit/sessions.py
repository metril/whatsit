"""Shooting sessions, their photo groups, and the one place that decides who may touch them.

A session belongs to a Homebox collection. Routes load a session only through require_session
and a photo only through require_photo, so the access rule cannot be skipped by a later route.
"""

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple
from uuid import UUID

from fastapi import Request

from whatsit.auth import CurrentUser
from whatsit.db import Database
from whatsit.errors import ApiError
from whatsit.schemas import AutoSave, Collection, Group, Photo, Session, SessionSummary

NOT_FOUND = ApiError(404, "not_found", "Not found")

BLOCKERS = ("ai_unsure", "duplicate", "new_tag", "size_needed", "size_unconfirmed", "unchecked")


def is_sure(
    *, checks: list[str], name: str, checked_rev: int | None, target_id: str | None
) -> bool:
    """The AI was sure, there is a name, the duplicate check ran since the last edit of what it
    looks at, nothing else needs a person, and the draft is not aimed at an item already there."""
    return (
        bool(name.strip())
        and checked_rev is not None
        and target_id is None
        and not any(b in checks for b in BLOCKERS)
    )


@dataclass(frozen=True)
class SessionRow:
    id: str
    collection_id: str
    collection_name: str
    created_by: int
    created_at: str
    finished_at: str | None
    auto_save_by: int | None = None
    auto_save_at: str | None = None
    ai_mode: str = "continuous"
    deleted_at: str | None = None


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
    purged_at: str | None


@dataclass(frozen=True)
class DraftRow:
    id: str
    session_id: str
    group_id: str
    collection_id: str
    place_id: str | None
    job_id: str | None
    value: str
    photo_id: str | None
    box: tuple[float, float, float, float] | None
    crop: tuple[float, float, float, float] | None
    checks: list[str]
    state: str
    revision: int
    approved_by: int | None
    homebox_id: str | None
    checked_rev: int | None = None
    target_id: str | None = None
    add_quantity: bool = False
    touched_at: str | None = None
    created_at: str = ""
    approved_how: str | None = None


def may_auto_save(session: SessionRow, draft: DraftRow) -> bool:
    """Auto-save is on, the draft is sure, no person has touched it, and it was read after the
    switch went on. Nothing else lets a draft go to Homebox without a person approving it."""
    return (
        session.auto_save_by is not None
        and session.auto_save_at is not None
        and draft.touched_at is None
        and draft.created_at >= session.auto_save_at
        and is_sure(
            checks=draft.checks,
            name=str(json.loads(draft.value).get("name", "")),
            checked_rev=draft.checked_rev,
            target_id=draft.target_id,
        )
    )


def _session(row: Any) -> SessionRow:
    return SessionRow(
        row["id"],
        row["collection_id"],
        row["collection_name"],
        row["created_by"],
        row["created_at"],
        row["finished_at"],
        row["auto_save_by"],
        row["auto_save_at"],
        row["ai_mode"],
        row["deleted_at"],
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


async def find_draft(db: Database, draft_id: str) -> DraftRow | None:
    """A draft of a photo that was deleted is not found: it leaves the sheet with its photo."""
    row = await db.fetchone(
        "SELECT d.*, s.collection_id, g.place_id FROM drafts d "
        "JOIN sessions s ON s.id = d.session_id JOIN photo_groups g ON g.id = d.group_id "
        "LEFT JOIN photos p ON p.id = d.photo_id "
        "WHERE d.id = ? AND (p.id IS NULL OR p.deleted_at IS NULL)",
        (draft_id,),
    )
    if row is None:
        return None
    return DraftRow(
        id=row["id"],
        session_id=row["session_id"],
        group_id=row["group_id"],
        collection_id=row["collection_id"],
        place_id=row["place_id"],
        job_id=row["job_id"],
        value=row["value"],
        photo_id=row["photo_id"],
        box=None if row["box"] is None else tuple(json.loads(row["box"])),
        crop=None if row["crop"] is None else tuple(json.loads(row["crop"])),
        checks=json.loads(row["checks"]),
        state=row["state"],
        revision=row["revision"],
        approved_by=row["approved_by"],
        homebox_id=row["homebox_id"],
        checked_rev=row["checked_rev"],
        target_id=row["target_id"],
        add_quantity=bool(row["add_quantity"]),
        touched_at=row["touched_at"],
        created_at=row["created_at"],
        approved_how=row["approved_how"],
    )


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


async def require_group(request: Request, group_id: UUID, user: CurrentUser) -> GroupRow:
    """A group, through its session: someone else's looks like it does not exist."""
    group = await find_group(request.app.state.db, str(group_id))
    if group is None:
        raise NOT_FOUND
    await require_session(request, UUID(group.session_id), user)
    return group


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


async def require_draft(request: Request, draft_id: UUID, user: CurrentUser) -> DraftRow:
    """A draft, through its session: someone else's looks like it does not exist."""
    draft = await find_draft(request.app.state.db, str(draft_id))
    if draft is None:
        raise NOT_FOUND
    await require_session(request, UUID(draft.session_id), user)
    return draft


# -- what people see -----------------------------------------------------------------------------


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


class _Shot(NamedTuple):
    """What ordering needs of a photo."""

    id: str
    uploaded_by: int
    seq: int
    taken_at: str


_EARLIEST = datetime.min.replace(tzinfo=UTC)


def order_photos[T: _Shot](photos: list[T]) -> list[tuple[T, datetime]]:
    """Photos by time taken, but one person's photos never leave the order they were shot in.

    A phone clock that jumps back does not move a photo before an earlier one of the same person:
    it takes the latest time seen before it. Ties fall back to seq, then id, so the order is stable.
    """
    latest: dict[int, datetime] = {}
    effective: dict[str, datetime] = {}
    for photo in sorted(photos, key=lambda p: (p.uploaded_by, p.seq, p.id)):
        taken = max(_time(photo.taken_at), latest.get(photo.uploaded_by, _EARLIEST))
        latest[photo.uploaded_by] = effective[photo.id] = taken
    ordered = sorted(photos, key=lambda p: (effective[p.id], p.seq, p.id))
    return [(p, effective[p.id]) for p in ordered]


def _shown(row: Any) -> Photo:
    return Photo(
        id=row["id"],
        group_id=row["group_id"],
        state=row["state"],
        width=row["width"],
        height=row["height"],
        taken_at=row["taken_at"],
        taken_by=row["taken_by"],
        purged=row["purged_at"] is not None,
    )


async def _shots(db: Database, session_id: str) -> list[Any]:
    return await db.fetchall(
        "SELECT id, group_id, uploaded_by, seq, taken_at FROM photos "
        "WHERE session_id = ? AND deleted_at IS NULL",
        (session_id,),
    )


async def _groups(db: Database, session_id: str) -> list[Group]:
    group_rows = await db.fetchall("SELECT * FROM photo_groups WHERE session_id = ?", (session_id,))
    photo_rows = await db.fetchall(
        "SELECT p.*, u.name AS taken_by FROM photos p JOIN users u ON u.id = p.uploaded_by "
        "WHERE p.session_id = ? AND p.deleted_at IS NULL",
        (session_id,),
    )
    # A big session is many thousands of rows to sort and wrap: not on the thread that answers
    # everyone else.
    return await asyncio.to_thread(_assemble, group_rows, photo_rows)


def _assemble(group_rows: list[Any], photo_rows: list[Any]) -> list[Group]:
    groups = [_group(r) for r in group_rows]
    by_id = {r["id"]: r for r in photo_rows}
    by_group: dict[str, list[Photo]] = {}
    first: dict[str, tuple[datetime, int, str]] = {}
    for shot, when in order_photos(
        [_Shot(r["id"], r["uploaded_by"], r["seq"], r["taken_at"]) for r in photo_rows]
    ):
        row = by_id[shot.id]
        by_group.setdefault(row["group_id"], []).append(_shown(row))
        first.setdefault(row["group_id"], (when, shot.seq, shot.id))
    shown = [g for g in groups if g.id in by_group]  # a group with no photos is not shown
    shown.sort(key=lambda g: first[g.id])
    return [
        Group(id=g.id, place_id=g.place_id, place_path=g.place_path, photos=by_group[g.id])
        for g in shown
    ]


async def _name(db: Database, user_id: int) -> str:
    row = await db.fetchone("SELECT name FROM users WHERE id = ?", (user_id,))
    return row["name"] if row else ""


async def session_view(db: Database, row: SessionRow) -> Session:
    auto = None
    if row.auto_save_by is not None and row.auto_save_at is not None:
        auto = AutoSave(by=await _name(db, row.auto_save_by), at=row.auto_save_at)
    return Session(
        id=row.id,
        collection=Collection(id=row.collection_id, name=row.collection_name),
        created_by=await _name(db, row.created_by),
        created_at=row.created_at,
        finished=row.finished_at is not None,
        groups=await _groups(db, row.id),
        auto_save=auto,
        ai_mode=row.ai_mode,
    )


async def group_view(db: Database, row: GroupRow) -> Group:
    """One group, in the order the whole session would show it, without building the session."""
    shots = await _shots(db, row.session_id)
    ordered = order_photos(
        [_Shot(r["id"], r["uploaded_by"], r["seq"], r["taken_at"]) for r in shots]
    )
    mine = {r["id"] for r in shots if r["group_id"] == row.id}
    rows = {
        r["id"]: r
        for r in await db.fetchall(
            "SELECT p.*, u.name AS taken_by FROM photos p JOIN users u ON u.id = p.uploaded_by "
            "WHERE p.group_id = ? AND p.deleted_at IS NULL",
            (row.id,),
        )
    }
    photos = [_shown(rows[shot.id]) for shot, _ in ordered if shot.id in mine and shot.id in rows]
    return Group(id=row.id, place_id=row.place_id, place_path=row.place_path, photos=photos)


def blind_group(row: GroupRow, place_id: str | None, place_path: list[str]) -> Group:
    """What someone who may not read the session is told about a group they just created: their
    own place as they sent it, and no photos."""
    return Group(id=row.id, place_id=place_id, place_path=place_path, photos=[])


async def can_read(request: Request, row: SessionRow, user: CurrentUser) -> bool:
    """For answers to uploads, which must not wait for Homebox: only what is already saved."""
    return await request.app.state.memberships.saved(user, row.collection_id)


# A draft the sheet shows (see drafts_view): its group has a photo that is not removed, its own
# photo is not removed, and it is a person's, touched, or from the read that stands.
_SHOWN = (
    "EXISTS (SELECT 1 FROM photos p WHERE p.group_id = d.group_id AND p.deleted_at IS NULL "
    "AND p.state IN ('ready', 'stored')) "
    "AND (d.photo_id IS NULL OR NOT EXISTS (SELECT 1 FROM photos p WHERE p.id = d.photo_id "
    "AND p.deleted_at IS NOT NULL)) "
    "AND (d.job_id IS NULL OR d.touched_at IS NOT NULL OR d.job_id = (SELECT j.id FROM jobs j "
    "WHERE j.group_id = d.group_id AND j.kind = 'recognise' AND j.state = 'done' "
    "ORDER BY j.created_at DESC, j.rowid DESC LIMIT 1))"
)


async def summaries(db: Database, collection_id: str) -> list[SessionSummary]:
    rows = await db.fetchall(
        "SELECT s.id, s.created_at, s.finished_at, u.name AS created_by, "
        "(SELECT COUNT(*) FROM photos p WHERE p.session_id = s.id AND p.deleted_at IS NULL) "
        "AS photo_count, "
        "(SELECT p.id FROM photos p WHERE p.session_id = s.id AND p.deleted_at IS NULL "
        "AND p.state = 'ready' ORDER BY p.uploaded_at, p.id LIMIT 1) AS cover, "
        "(SELECT COUNT(*) FROM drafts d WHERE d.session_id = s.id AND d.state = 'ready' "
        f"AND {_SHOWN}) AS to_review, "
        "(SELECT COUNT(*) FROM drafts d WHERE d.session_id = s.id "
        f"AND d.state IN ('approved', 'save_failed') AND {_SHOWN}) AS to_save, "
        "(SELECT COUNT(*) FROM labels l JOIN drafts d ON d.id = l.draft_id "
        "WHERE l.session_id = s.id AND l.state = 'ready' AND l.picked = 1 "
        "AND l.printed_at IS NULL AND d.state = 'saved' AND d.undone_at IS NULL "
        f"AND {_SHOWN}) AS to_print "
        "FROM sessions s JOIN users u ON u.id = s.created_by WHERE s.collection_id = ? "
        # A deleted shoot (its photos all removed, or it was deleted empty) is gone; one not yet
        # photographed is not. A live photo always lists it, so a late one brings it back.
        "AND (EXISTS (SELECT 1 FROM photos p WHERE p.session_id = s.id AND p.deleted_at IS NULL) "
        "OR (s.deleted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.session_id = s.id))) "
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
            to_review=r["to_review"],
            to_save=r["to_save"],
            to_print=r["to_print"],
        )
        for r in rows
    ]
