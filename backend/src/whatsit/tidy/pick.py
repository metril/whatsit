"""Pick items to tidy. Code alone scores them, worst first: no AI call is made here.

Reads Homebox and writes only whatsit's own tables. Nothing here changes an item in Homebox."""

import asyncio
import re
import sqlite3
import uuid
from typing import Any

from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.find.shortlist import place_path, place_paths
from whatsit.homebox_client import HomeboxClient, HomeboxError, HomeboxNotFound, find, is_place
from whatsit.schemas import Candidate, Place, Tidy, TidyIn, TidyItem, User
from whatsit.tidy.schema import (
    MAX_PER_TIDY,
    MAX_PREVIEW,
    MAX_READ,
    OPEN_STATES,
    PAGE,
    PLACES_PER_READ,
)

_CAMERA = re.compile(
    r"(img|dsc|dscn|dscf|pxl|mvimg|pict|image|photo)[ _-]?\d+(\.\w+)?", re.IGNORECASE
)
_GENERIC = frozenset(
    {"item", "items", "thing", "things", "stuff", "misc", "miscellaneous", "untitled", "unknown"}
)
_AI_PAUSED = "AI is paused, so Tidy can't suggest anything just now."
_LIMIT = "This month's AI limit is reached, so Tidy is paused until it's raised or the month ends."
_AI_OFF = "AI isn't set up, so Tidy can't suggest anything."


def _vague(name: str) -> bool:
    name = " ".join(name.split())
    if len(name) < 4 or name.isdigit() or _CAMERA.fullmatch(name):
        return True
    return name.casefold().rstrip("0123456789 #-_.") in _GENERIC


def needs(item: dict) -> tuple[int, list[str]]:
    """How much an item needs tidying, and why. Maker and model count only on an opened item:
    a list row doesn't carry them, and a guess would put a point on every row."""
    score, reasons = 0, []
    if _vague(str(item.get("name") or "")):
        score += 3
        reasons.append("vague name")
    if isinstance(item.get("tags"), list) and not item["tags"]:
        score += 2
        reasons.append("no tags")
    if not str(item.get("description") or "").strip():
        score += 1
        reasons.append("empty description")
    if ("manufacturer" in item or "modelNumber" in item) and not (
        str(item.get("manufacturer") or "").strip() or str(item.get("modelNumber") or "").strip()
    ):
        score += 1
        reasons.append("no maker or model")
    return score, reasons


def _inside(place: Place) -> list[str]:
    ids, stack = [], [place]
    while stack:
        node = stack.pop()
        ids.append(node.id)
        stack.extend(node.children)
    return ids


def _chunks(ids: list[str]) -> list[list[str]]:
    return [ids[i : i + PLACES_PER_READ] for i in range(0, len(ids), PLACES_PER_READ)]


async def _drain(
    client: HomeboxClient, chunk: list[str] | None, q: str | None, rows: dict, read: int, cap: int
) -> tuple[int, bool, int]:
    """Read a chunk page by page into `rows` until it ends or `read` reaches `cap`.
    (read so far, whether the chunk was read to its end, what Homebox says matches)."""
    page, first = 1, 0
    while read < cap:
        got, matching = await client.items_in(chunk, q, page=page, size=PAGE)
        first = matching if page == 1 else first
        read += len(got)
        rows.update({r["id"]: r for r in got if isinstance(r.get("id"), str)})
        if len(got) < PAGE or page * PAGE >= matching:
            return read, True, first
        page += 1
    return read, False, first


COUNTS_AT_ONCE = 5  # count reads sent together past the read cap


async def _count(client: HomeboxClient, chunk: list[str] | None, q: str | None) -> int:
    return (await client.items_in(chunk, q, page=1, size=1))[1]


async def preview(
    client: HomeboxClient, tree: list[Place], place_id: str | None, inside: bool, q: str | None
) -> tuple[list[Candidate], int, bool]:
    """Up to 200 items, worst first; at most 2 000 are read. (candidates, total, capped): `capped`
    says the total is only a lower bound.
    Items inside items count: they are found by walking the items in the places, level by level.
    Past the read cap the total is at least what Homebox counts for the places and items reached."""
    rows: dict[str, dict] = {}
    total = read = 0
    capped = False
    if place_id is None:
        read, _, total = await _drain(client, None, q, rows, 0, MAX_READ)
    else:
        hit = find(tree, place_id)
        if hit is None:
            raise ApiError(404, "not_found", "That place no longer exists.")
        parents = _inside(hit[0]) if inside else [place_id]
        walked: dict[str, dict] = {}
        frontier, known = list(parents), set(parents)
        counted: dict[tuple[str, ...], int] = {}  # what Homebox said for chunks already read
        walk_cap = MAX_READ if q is None else MAX_READ // 2  # a search needs room for its own read
        while frontier and not capped:
            level: list[str] = []
            for chunk in _chunks(frontier):
                found: dict[str, dict] = {}
                read, done, matching = await _drain(client, chunk, None, found, read, walk_cap)
                if found or done:
                    counted[tuple(chunk)] = matching
                walked.update(found)
                level += [i for i in found if i not in known]
                known.update(found)
                if not done:
                    capped = True
                    break
            frontier = level
        everywhere = list(known)
        if q is None:
            rows = walked
            if not capped:
                total = len(walked)
            else:  # what was read is counted already; only ids no read covered are asked about
                covered = {i for c in counted for i in c}
                rest = _chunks([i for i in everywhere if i not in covered])
                gate = asyncio.Semaphore(COUNTS_AT_ONCE)

                async def counted_once(chunk: list[str]) -> int:
                    async with gate:
                        return await _count(client, chunk, None)

                total = sum(counted.values()) + sum(
                    await asyncio.gather(*(counted_once(c) for c in rest))
                )
        else:
            for chunk in _chunks(everywhere):
                if read >= MAX_READ:  # not read: only counted, so the total stays exact
                    total += await _count(client, chunk, q)
                    continue
                read, _, matching = await _drain(client, chunk, q, rows, read, MAX_READ)
                total += matching
    found = []
    paths = place_paths(tree)
    for row in rows.values():
        if row.get("archived") or is_place(row):
            continue
        score, reasons = needs(row)
        name = str(row.get("name") or "")
        found.append(Candidate(
            id=row["id"], name=name, place=place_path(paths, row), score=score, reasons=reasons
        ))  # fmt: skip
    found.sort(key=lambda c: (-c.score, c.name.casefold(), c.id))
    return found[:MAX_PREVIEW], total, capped


def _paused(reason: str, message: str) -> ApiError:
    if reason == "ai_off":
        message = _AI_OFF
    elif reason == "limit":
        message = _LIMIT
    return ApiError(409, "ai_paused", message)


async def start(state: Any, user: User, cid: str, body: TidyIn) -> Tidy:
    """Queue up to 25 items for suggestions, leaving out any already open for this person.
    The caller has checked that the person is a member."""
    pause = state.jobs.find_gate()  # only a lasting pause blocks; others get a try
    if pause is not None:
        raise _paused(pause.reason, pause.message)
    if len(body.item_ids) > MAX_PER_TIDY:
        raise ApiError(422, "too_many", f"Up to {MAX_PER_TIDY} items at a time.")
    db = state.db
    marks = ",".join("?" * len(OPEN_STATES))
    open_ids = {
        r["item_id"]
        for r in await db.fetchall(
            f"SELECT item_id FROM tidy_items WHERE user_id = ? AND collection_id = ? "
            f"AND state IN ({marks})",
            (user.id, cid, *OPEN_STATES),
        )
    }
    wanted = [i for i in body.item_ids if i not in open_ids]
    if not wanted:
        raise ApiError(409, "already_open", "Those items are already being tidied.")
    client = await state.memberships.client(user, cid)
    try:
        reads = await asyncio.gather(*(client.item(i) for i in wanted), return_exceptions=True)
    except HomeboxError as exc:  # pragma: no cover: gather returns them
        raise await state.memberships.translate(user, cid, exc) from None
    names: dict[str, str] = {}
    for item_id, read in zip(wanted, reads, strict=True):
        if isinstance(read, HomeboxNotFound):
            continue  # not in this collection, or gone: nothing to tidy
        if isinstance(read, HomeboxError):
            raise await state.memberships.translate(user, cid, read) from None
        if isinstance(read, BaseException):
            raise read
        if not read.get("archived") and not is_place(read):
            names[item_id] = str(read.get("name") or "")[:255]
    if not names:
        raise ApiError(409, "nothing_to_tidy", "None of those items can be tidied.")
    now, tid = utcnow(), str(uuid.uuid4())
    rows = [(str(uuid.uuid4()), item_id, name) for item_id, name in names.items()]
    try:
        await db.execute_atomic(
            [
                (
                    "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, "
                    "touched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (tid, user.id, cid, int(body.photos), int(body.places), now, now),
                ),
                *(
                    (
                        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, "
                        "name, position, state) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued')",
                        (row_id, tid, user.id, cid, item_id, name, i),
                    )
                    for i, (row_id, item_id, name) in enumerate(rows)
                ),
            ]
        )
    except sqlite3.IntegrityError:  # another press got there first
        raise ApiError(409, "already_open", "Those items are already being tidied.") from None
    if (tidier := getattr(state, "tidier", None)) is not None:
        tidier.wake()
    url = (state.settings.get().homebox_url or "").rstrip("/")
    return Tidy(
        id=tid,
        collection_id=cid,
        photos=body.photos,
        places=body.places,
        created_at=now,
        items=[
            TidyItem(
                id=row_id,
                item_id=item_id,
                name=name,
                url=f"{url}/item/{item_id}" if url else None,
                revision=1,
                state="queued",
            )
            for row_id, item_id, name in rows
        ],
    )
