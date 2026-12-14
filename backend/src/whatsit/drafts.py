"""What a session's drafts look like right now: what the AI found, what people made by hand, and
how far each group's reading has got."""

import json
import logging
import sqlite3
from typing import Any
from uuid import uuid4

from whatsit.crops import crop_of
from whatsit.db import Database, utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxNotFound
from whatsit.jobs import OPEN, PARTLY, YOUNG, Jobs, in_order, version_of
from whatsit.recognise.rules import clean_text
from whatsit.recognise.sizes import is_fastener
from whatsit.saving import TARGET_GONE
from whatsit.schemas import Draft, DraftEdit, DraftsOut, Duplicate, GroupAi, ItemHit, Tag, User
from whatsit.sessions import (
    BLOCKERS,
    NOT_FOUND,
    DraftRow,
    GroupRow,
    SessionRow,
    find_draft,
    is_sure,
)
from whatsit.spending import stamp

log = logging.getLogger(__name__)
FIELDS = ("name", "description", "manufacturer", "model_number", "serial_number", "size", "notes")
IDENTITY = ("name", "manufacturer", "model_number", "serial_number", "size")  # edit: check again
__all__ = ["BLOCKERS", "is_sure"]  # the rule lives in sessions.py; the saver cannot reach this file
CAN_UNDO_WHERE = (
    "(d.state = 'saved' AND d.undone_at IS NULL AND d.target_id IS NULL "
    "AND d.saved_item IS NOT NULL AND EXISTS (SELECT 1 FROM save_steps s WHERE s.draft_id = d.id "
    "AND s.step = 'create' AND s.outcome = 'done') AND NOT EXISTS (SELECT 1 FROM photos p "
    "WHERE p.group_id = d.group_id AND p.purged_at IS NOT NULL))"
)
CAN_UNDO = f"{CAN_UNDO_WHERE} AS can_undo"
CODES = (
    "(SELECT json_group_array(t) FROM (SELECT j.value ->> 'text' AS t FROM photos p, "
    "json_each(p.codes) j WHERE p.group_id = d.group_id AND p.deleted_at IS NULL "
    "GROUP BY t ORDER BY MIN(p.rowid), MIN(j.key))) AS codes"
)
WITH_APPROVER = (
    f"SELECT d.*, u.name AS approver, {CAN_UNDO}, {CODES} FROM drafts d "
    "LEFT JOIN users u ON u.id = d.approved_by"
)


def draft_of(row: Any, homebox_url: str | None = None, *, correcting: bool = False) -> Draft:
    value = json.loads(row["value"])
    box = None if row["box"] is None else tuple(json.loads(row["box"]))
    crop = None if row["crop"] is None else tuple(json.loads(row["crop"]))
    link = None
    if homebox_url and row["homebox_id"]:
        link = f"{homebox_url.rstrip('/')}/item/{row['homebox_id']}"
    return Draft(
        id=row["id"],
        group_id=row["group_id"],
        by="person" if row["job_id"] is None else "ai",
        **{f: str(value.get(f, "")) for f in FIELDS},
        quantity=int(value.get("quantity", 1)),
        tags=[Tag(**t) for t in value.get("tags", [])],
        new_tags=[str(n) for n in value.get("new_tags", [])],
        custom={str(k): str(v) for k, v in (value.get("custom") or {}).items()},
        photo_id=row["photo_id"],
        box=box,
        checks=json.loads(row["checks"]),
        duplicates=[Duplicate(**d) for d in json.loads(row["duplicates"])],
        state=row["state"],
        revision=row["revision"],
        approved_by=row["approver"],
        problem=row["problem"],
        crop=crop_of(box, crop),
        homebox_url=link,
        note=row["note"],
        sure=is_sure(
            checks=json.loads(row["checks"]),
            name=str(value.get("name", "")),
            checked_rev=row["checked_rev"],
            target_id=row["target_id"],
        ),
        target_id=row["target_id"],
        target_name=row["target_name"],
        add_quantity=bool(row["add_quantity"]),
        correcting=correcting,
        can_undo=bool(row["can_undo"]),
        auto=row["approved_how"] == "auto",
        codes=json.loads(row["codes"] or "[]"),
    )


async def add_by_hand(db: Database, group: GroupRow, name: str, quantity: int) -> Draft:
    """ "Fill in by hand": a person's draft, touched from the start, so the AI never replaces it."""
    now = utcnow()
    row = await db.fetchone(
        "SELECT COALESCE(MAX(position) + 1, 0) AS next FROM drafts WHERE group_id = ?", (group.id,)
    )
    value = json.dumps({"name": name, "quantity": quantity})
    made = str(uuid4())
    await db.execute(
        "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, value, "
        "photo_id, box, checks, touched_at, created_at) "
        "VALUES (?, ?, ?, NULL, ?, NULL, ?, NULL, NULL, '[\"unchecked\"]', ?, ?)",
        (made, group.session_id, group.id, row["next"], value, now, now),
    )
    saved = await db.fetchone(f"{WITH_APPROVER} WHERE d.id = ?", (made,))
    return draft_of(saved)


async def drafts_view(
    db: Database, jobs, session: SessionRow, *, homebox_url: str | None = None
) -> DraftsOut:
    photos = await db.fetchall(
        "SELECT id, group_id, sha256, state, uploaded_by, seq, taken_at, deleted_at, purged_at "
        "FROM photos WHERE session_id = ?",
        (session.id,),
    )
    made = {
        r["id"]: r["created_at"]
        for r in await db.fetchall(
            "SELECT id, created_at FROM photo_groups WHERE session_id = ?", (session.id,)
        )
    }
    ready: dict[str, list[Any]] = {}
    unready: set[str] = set()
    gone: set[str] = set()
    for p in photos:
        if p["deleted_at"] is not None:
            gone.add(p["id"])
        elif p["state"] == "ready":
            ready.setdefault(p["group_id"], []).append(p)
        elif p["state"] == "stored":  # still being made ready; an unreadable one never will be
            unready.add(p["group_id"])
    job_rows: dict[str, list[Any]] = {}
    for j in await db.fetchall(
        "SELECT j.* FROM jobs j JOIN photo_groups g ON g.id = j.group_id "
        "WHERE g.session_id = ? AND j.kind = 'recognise' ORDER BY j.created_at, j.rowid",
        (session.id,),
    ):
        job_rows.setdefault(j["group_id"], []).append(j)
    correcting = {
        r["draft_id"]
        for r in await db.fetchall(
            "SELECT j.draft_id FROM jobs j JOIN photo_groups g ON g.id = j.group_id "
            "WHERE g.session_id = ? AND j.kind = 'correct' AND j.state IN ('queued', 'running')",
            (session.id,),
        )
    }
    draft_rows = await db.fetchall(
        f"SELECT d.*, u.name AS approver, {CAN_UNDO}, {CODES} FROM drafts d "
        "JOIN photo_groups g ON g.id = d.group_id "
        "LEFT JOIN users u ON u.id = d.approved_by WHERE d.session_id = ? AND d.state != 'merged' "
        "ORDER BY g.created_at, d.group_id, d.position, d.created_at, d.id",
        (session.id,),
    )
    paused = jobs.gate()
    old = stamp(jobs.now() - YOUNG)
    groups: dict[str, GroupAi] = {}
    shown: dict[str, str | None] = {}
    for gid in sorted(set(ready) | unready):
        mine = job_rows.get(gid, [])
        # Removed photos are not read again; if every photo is removed, the read that was made
        # while they existed still stands.
        shots = [p for p in ready.get(gid, []) if p["purged_at"] is None] or ready.get(gid, [])
        version = version_of(in_order(shots)) if gid in ready else None
        done = [j for j in mine if j["state"] == "done"]
        pick = done[-1] if done else None  # an older read's drafts were replaced by a later one
        current = pick if pick is not None and pick["version"] == version else None
        live = next((j for j in reversed(mine) if j["state"] in ("queued", "running")), None)
        failed = next(
            (j for j in reversed(mine) if j["state"] == "failed" and j["version"] == version), None
        )
        by_person = any(d["group_id"] == gid and d["job_id"] is None for d in draft_rows)
        message = None
        if live is not None and live["state"] == "running":
            state = "reading"
        elif live is not None and not live["asked"] and made[gid] < old:
            state = "unread"  # too old to start by itself
        elif (
            live is not None
            and not live["asked"]
            and session.ai_mode == "batch"
            and session.finished_at is None
        ):
            state = "held"  # a batch shoot: read at Finish, or when someone says Read now
        elif live is not None and paused is not None:
            state, message = "paused", paused.message
        elif live is not None:
            state = "waiting"
        elif current is not None:
            state = "done"
        elif failed is not None:
            state, message = "failed", failed["problem"]
        elif gid in unready:
            state = "waiting"
        elif by_person:
            state = "done"
        else:
            state = "unread"
        shown[gid] = pick["id"] if pick else None
        groups[gid] = GroupAi(
            state=state,
            message=message,
            stale=pick is not None and current is None,
            photos_read=len(json.loads(pick["photo_ids"])) if pick else 0,
        )
    drafts = [
        draft_of(d, homebox_url, correcting=d["id"] in correcting)
        for d in draft_rows
        if d["group_id"] in groups
        and d["photo_id"] not in gone
        and (
            d["job_id"] is None
            or d["touched_at"] is not None
            or d["job_id"] == shown[d["group_id"]]
        )
    ]
    return DraftsOut(groups=groups, drafts=drafts)


# -- what people do to a draft -------------------------------------------------------------------

CHANGED = ApiError(409, "draft_changed", "Someone changed this item. Look at it again.")


async def _fresh(db: Database, draft_id: str, homebox_url: str | None) -> Draft:
    row = await db.fetchone(f"{WITH_APPROVER} WHERE d.id = ?", (draft_id,))
    if row is None:
        raise NOT_FOUND
    live = await db.fetchone(
        "SELECT 1 FROM jobs WHERE kind = 'correct' AND draft_id = ? "
        "AND state IN ('queued', 'running')",
        (draft_id,),
    )
    return draft_of(row, homebox_url, correcting=live is not None)


NEEDS_PLACE = ApiError(422, "needs_place", "Choose a place for this item first.")


async def _refusal(db: Database, draft_id: str, revision: int) -> ApiError:
    """Why a change did not happen: it is gone, someone got there first, or it may not change."""
    row = await db.fetchone(
        "SELECT d.state, d.revision, g.place_id, d.target_id, "
        "EXISTS (SELECT 1 FROM photos p WHERE p.id = d.photo_id AND p.deleted_at IS NOT NULL) "
        "AS photo_gone FROM drafts d JOIN photo_groups g ON g.id = d.group_id WHERE d.id = ?",
        (draft_id,),
    )
    if row is None or row["photo_gone"]:
        return NOT_FOUND
    if row["revision"] != revision:
        return CHANGED
    if row["state"] in ("saving", "saved"):
        return ApiError(409, "draft_locked", "This item is being saved or is in Homebox already.")
    if row["state"] == "skipped":
        return ApiError(409, "draft_locked", "This item was skipped. Bring it back first.")
    partly = await db.fetchone(
        "SELECT 1 FROM save_steps WHERE draft_id = ? AND step = 'create' AND outcome = 'done'",
        (draft_id,),
    )
    if partly is not None:
        return ApiError(
            409,
            "draft_locked",
            "This item is partly in Homebox. Finish saving, then change it there.",
        )
    if row["place_id"] is None and row["target_id"] is None:
        return NEEDS_PLACE
    if row["state"] == "ready":
        return CHANGED  # open and unchanged, so what moved is its place
    return ApiError(409, "draft_locked", "That cannot be done to this item now.")


async def _change(
    db: Database,
    draft: DraftRow,
    revision: int,
    sets: dict[str, Any],
    states: tuple[str, ...],
    *,
    also: str = "",
    also_params: tuple[Any, ...] = (),
    homebox_url: str | None = None,
) -> Draft:
    """One statement: only if nobody changed the draft since `revision` and it is in a state this
    may happen in. It adds one to the revision and marks the draft as a person's, so a later read
    of the photos never replaces it."""
    columns = ", ".join(f"{name} = ?" for name in sets)
    marks = ", ".join("?" for _ in states)
    row = await db.fetchone(
        f"UPDATE drafts SET {columns}, revision = revision + 1, touched_at = ? "
        f"WHERE id = ? AND revision = ? AND state IN ({marks}) {also} RETURNING id",
        (*sets.values(), utcnow(), draft.id, revision, *states, *also_params),
    )
    if row is None:
        raise await _refusal(db, draft.id, revision)
    return await _fresh(db, draft.id, homebox_url)


def _new_tags(names: list[str]) -> list[str]:
    """What a person typed or kept: clean, no repeats, a few."""
    seen: dict[str, str] = {}
    for name in names:
        text = clean_text(name, 50)
        if text:
            seen.setdefault(text.casefold(), text)
    return list(seen.values())[:10]


async def edit(
    db: Database,
    draft: DraftRow,
    change: DraftEdit,
    user: User,
    *,
    tags: list[Tag] | None = None,
    homebox_url: str | None = None,
    custom: dict[str, str] | None = None,
) -> Draft:
    """The duplicate check writes `checks` and `duplicates` without a new revision, so a change
    that lost to it is made again from what it left, as long as the revision is still the one the
    person saw."""
    for _ in range(3):
        try:
            return await _edit(
                db, draft, change, user, tags=tags, homebox_url=homebox_url, custom=custom
            )
        except ApiError as exc:
            row = await db.fetchone("SELECT revision FROM drafts WHERE id = ?", (draft.id,))
            if exc.code != "draft_changed" or row is None or row["revision"] != change.revision:
                raise
    return await _edit(db, draft, change, user, tags=tags, homebox_url=homebox_url, custom=custom)


async def _edit(
    db: Database,
    draft: DraftRow,
    change: DraftEdit,
    user: User,
    *,
    tags: list[Tag] | None = None,
    homebox_url: str | None = None,
    custom: dict[str, str] | None = None,
) -> Draft:
    """`tags` are already checked against the collection, `custom` against the configured names.
    `ai_value` is never touched."""
    given = change.model_fields_set
    value = json.loads(draft.value)
    before = dict(value)
    for name in FIELDS:
        if name in given:
            value[name] = getattr(change, name)
    if "quantity" in given:
        value["quantity"] = change.quantity
    if tags is not None:
        value["tags"] = [{"id": t.id, "name": t.name} for t in tags]
    if custom is not None:
        value["custom"] = {k: v for k, v in custom.items() if v}
    # Read now, and written back only if still so: the check may have written since `draft`.
    now = await db.fetchone(
        "SELECT checks, duplicates, dismissed FROM drafts WHERE id = ?", (draft.id,)
    )
    if now is None:
        raise NOT_FOUND
    checks = json.loads(now["checks"])
    if "size" in given:
        checks = [c for c in checks if c != "size_unconfirmed"]
        if value["size"]:
            checks = [c for c in checks if c != "size_needed"]
    if ("size" in given or "name" in given) and not value["size"]:
        if is_fastener(str(value.get("name", ""))) and "assortment" not in checks:
            checks += [] if "size_needed" in checks else ["size_needed"]
    if change.size_action == "no_size":
        value["size"] = ""
        checks = [c for c in checks if c not in ("size_needed", "size_unconfirmed")]
    elif change.size_action == "confirm":
        checks = [c for c in checks if c != "size_unconfirmed"]
    if "new_tags" in given:
        value["new_tags"] = _new_tags(change.new_tags)
        checks = [c for c in checks if c != "new_tag"] + (["new_tag"] if value["new_tags"] else [])
    sets: dict[str, Any] = {
        "value": json.dumps(value),
        "checks": json.dumps(checks),
        "state": "ready",  # an approval was for the old values
        "problem": None,
        "approved_by": None,
        "approved_at": None,
        "approved_how": None,
    }
    if any(value.get(f) != before.get(f) for f in IDENTITY):
        if "unchecked" not in checks:
            checks.append("unchecked")  # what was checked is not what is there now
        sets["checks"] = json.dumps(checks)
        sets["checked_rev"] = None
    if change.dup_action == "different":
        shown = [d["id"] for d in json.loads(now["duplicates"])]
        kept = list(dict.fromkeys([*json.loads(now["dismissed"]), *shown]))
        sets["dismissed"] = json.dumps(kept)
        sets["duplicates"] = "[]"
        checks = [c for c in checks if c != "duplicate"]
        sets["checks"] = json.dumps(checks)
    if "photo_id" in given and change.photo_id != draft.photo_id:
        mine = await db.fetchone(
            "SELECT 1 FROM photos WHERE id = ? AND group_id = ? AND state = 'ready' "
            "AND deleted_at IS NULL",
            (change.photo_id, draft.group_id),
        )
        if mine is None:
            raise ApiError(422, "bad_photo", "Pick one of this group's photos.")
        sets |= {"photo_id": change.photo_id, "box": None, "crop": None}
    if "crop" in given:
        sets["crop"] = None if change.crop is None else json.dumps(change.crop)
    return await _change(
        db,
        draft,
        change.revision,
        sets,
        OPEN,
        also=f"AND {PARTLY} AND checks = ? AND duplicates = ? AND dismissed = ?",
        also_params=(now["checks"], now["duplicates"], now["dismissed"]),
        homebox_url=homebox_url,
    )


async def approve(
    db: Database,
    memberships,
    draft: DraftRow,
    revision: int,
    user: User,
    *,
    homebox_url: str | None = None,
) -> Draft:
    """One person says this one draft may go to Homebox. Nothing is sent to Homebox here."""
    if draft.revision != revision or draft.state != "ready":
        raise await _refusal(db, draft.id, revision)
    if "size_needed" in draft.checks:
        raise ApiError(422, "needs_size", 'Choose a size, or tap "It has no size".')
    if "size_unconfirmed" in draft.checks:
        raise ApiError(422, "check_size", "Confirm the size first.")
    if draft.place_id is None and draft.target_id is None:
        raise NEEDS_PLACE  # an item that is there already needs no place
    await memberships.client(user, draft.collection_id)  # refuses a key Homebox turned down
    return await _approved(db, draft, revision, user, "one", homebox_url)


# Still the place and the photo the person saw: either may have changed during an await.
STILL_PHOTO = (
    "AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id = drafts.photo_id "
    "AND p.deleted_at IS NOT NULL)"
)
STILL = "AND (SELECT place_id FROM photo_groups g WHERE g.id = drafts.group_id) = ? " + STILL_PHOTO


async def _approved(
    db: Database,
    draft: DraftRow,
    revision: int,
    user: User,
    how: str,
    homebox_url: str | None = None,
) -> Draft:
    sets = {
        "state": "approved",
        "approved_by": user.id,
        "approved_at": utcnow(),
        "approved_how": how,
        "problem": None,
    }
    if draft.target_id is not None:
        also, params = STILL_PHOTO, ()
    else:
        also, params = STILL, (draft.place_id,)
    if how == "auto":
        also += " AND touched_at IS NULL"
    return await _change(
        db,
        draft,
        revision,
        sets,
        ("ready",),
        also=also,
        also_params=params,
        homebox_url=homebox_url,
    )


def sure_row(draft: DraftRow) -> bool:
    return is_sure(
        checks=draft.checks,
        name=str(json.loads(draft.value).get("name", "")),
        checked_rev=draft.checked_rev,
        target_id=draft.target_id,
    )


async def approve_sure(
    db: Database, memberships, jobs, session: SessionRow, user: User
) -> tuple[int, int]:
    """Approve every sure draft on the sheet, each only if still as it was read: (approved, left).
    Nothing is sent to Homebox here; the key is checked once, first."""
    await memberships.client(user, session.collection_id)
    shown = await drafts_view(db, jobs, session)  # exactly what the sheet shows
    rows = [{"id": d.id} for d in shown.drafts if d.state == "ready"]
    correcting = {d.id for d in shown.drafts if d.correcting}
    approved = left = 0
    for r in rows:
        draft = await find_draft(db, r["id"])
        if draft is None or draft.state != "ready":
            continue
        if draft.place_id is None or not sure_row(draft) or draft.id in correcting:
            left += 1
            continue
        try:
            await _approved(db, draft, draft.revision, user, "sure")
            approved += 1
        except ApiError:
            left += 1  # changed, taken or approved by someone else since it was read
    return approved, left


async def set_target(
    db: Database,
    client: HomeboxClient | None,
    draft: DraftRow,
    revision: int,
    item_id: str | None,
    add_quantity: bool,
    *,
    homebox_url: str | None = None,
) -> Draft:
    """Aim the draft at an item already in Homebox (its photos are added to it), or back at a new
    one. The item is read once to see that it is there. Its duplicate warning is answered."""
    target_name = None
    if item_id is not None:
        if client is None:
            raise ValueError("a client is needed to look at the item")
        try:
            found = await client.item(item_id)
            name = found.get("name")
            target_name = name.strip()[:200] or None if isinstance(name, str) else None
        except HomeboxNotFound:
            raise ApiError(404, "target_gone", TARGET_GONE) from None
    begun = await db.fetchall(
        "SELECT step FROM save_steps WHERE draft_id = ? AND (step IN ('create', 'quantity') "
        "OR step LIKE 'photo:%')",
        (draft.id,),
    )
    steps = {r["step"] for r in begun}
    if steps and (
        item_id != draft.target_id or ("quantity" in steps and add_quantity != draft.add_quantity)
    ):
        raise ApiError(
            409,
            "draft_locked",
            "Saving this item has started. Finish saving, then change it there.",
        )
    for _ in range(3):  # the duplicate check writes `checks` without a new revision
        now = await db.fetchone("SELECT checks, duplicates FROM drafts WHERE id = ?", (draft.id,))
        if now is None:
            raise NOT_FOUND
        checks = [c for c in json.loads(now["checks"]) if c != "duplicate"]
        sets = {
            "target_id": item_id,
            "target_name": target_name,
            "add_quantity": int(bool(add_quantity and item_id)),
            "checks": json.dumps(checks),
            "duplicates": "[]",
            "state": "ready",  # an approval was for the old aim
            **NO_APPROVAL,
        }
        try:
            made = await _change(
                db,
                draft,
                revision,
                sets,
                OPEN,
                also=f"AND {PARTLY} AND checks = ? AND duplicates = ?",
                also_params=(now["checks"], now["duplicates"]),
                homebox_url=homebox_url,
            )
        except ApiError as exc:
            row = await db.fetchone("SELECT revision FROM drafts WHERE id = ?", (draft.id,))
            if exc.code != "draft_changed" or row is None or row["revision"] != revision:
                raise
            continue
        if item_id != draft.target_id:  # only the look at the old item can be left over
            await db.execute(
                "DELETE FROM save_steps WHERE draft_id = ? AND step = 'target'", (draft.id,)
            )
        return made
    raise CHANGED


def item_hit(row: dict, homebox_url: str | None) -> ItemHit | None:
    """An item row from Homebox as a hit; None when it has no id."""
    item_id = row.get("id")
    if not isinstance(item_id, str):
        return None
    place = ""
    for key in ("parent", "location"):
        found = row.get(key)
        if isinstance(found, dict) and isinstance(found.get("name"), str):
            place = found["name"]
            break
    return ItemHit(
        id=item_id,
        name=clean_text(str(row.get("name") or ""), 255),
        place=clean_text(place, 255),
        url=f"{homebox_url.rstrip('/')}/item/{item_id}" if homebox_url else None,
    )


async def find_items(
    client: HomeboxClient, q: str, *, homebox_url: str | None = None
) -> list[ItemHit]:
    """Items of the collection that match `q`, for choosing the one to add photos to."""
    hits = []
    for row in await client.search_items(q.strip(), 10):
        hit = item_hit(row, homebox_url)
        if hit is not None:
            hits.append(hit)
    return hits


NO_APPROVAL: dict[str, Any] = {
    "approved_by": None,
    "approved_at": None,
    "approved_how": None,
    "problem": None,
}


async def skip(
    db: Database, draft: DraftRow, revision: int, *, homebox_url: str | None = None
) -> Draft:
    sets = {"state": "skipped", **NO_APPROVAL}
    return await _change(
        db, draft, revision, sets, OPEN, also=f"AND {PARTLY}", homebox_url=homebox_url
    )


async def reopen(
    db: Database, draft: DraftRow, revision: int, *, homebox_url: str | None = None
) -> Draft:
    """Back to `ready`; the steps already done are kept. A draft still `saving` may come back only
    while its approver's key cannot be used, because then nothing is going to save it."""
    waiting = (
        "AND (state != 'saving' OR EXISTS (SELECT 1 FROM users u WHERE u.id = drafts.approved_by "
        "AND (u.homebox_token IS NULL OR u.homebox_rejected_at IS NOT NULL)))"
    )
    sets = {"state": "ready", **NO_APPROVAL}
    return await _change(
        db,
        draft,
        revision,
        sets,
        ("approved", "skipped", "save_failed", "saving"),
        also=waiting,
        homebox_url=homebox_url,
    )


async def ask_correction(
    db: Database,
    jobs: Jobs,
    draft: DraftRow,
    revision: int,
    words: str,
    user: User,
    *,
    homebox_url: str | None = None,
) -> Draft:
    """A person says in words what is wrong with a draft. The photos are read again with the
    words in the job queue, so the spending limit applies and shooting never waits. Nothing
    changes now; the draft says `correcting` until the answer is in or dropped."""
    text = clean_text(words, 500)
    if not text:
        raise ApiError(422, "no_words", "Say what is wrong with it.")
    open_now = await db.fetchone(  # a person asked for a change: auto-save must leave it alone
        "UPDATE drafts SET touched_at = COALESCE(touched_at, ?) "
        f"WHERE id = ? AND revision = ? AND {PARTLY} "
        f"AND state IN ({', '.join('?' for _ in OPEN)}) RETURNING 1",
        (utcnow(), draft.id, revision, *OPEN),
    )
    if open_now is None:
        raise await _refusal(db, draft.id, revision)
    await jobs.queue_correction(draft.id, draft.group_id, revision, text, user.id)
    return await _fresh(db, draft.id, homebox_url)


# -- merge and split ------------------------------------------------------------------------------


def _lock_check(draft_id: str, revision: int, extra: str = "", params: tuple[Any, ...] = ()):
    """A statement that breaks a NOT NULL rule, so the whole transaction is undone, unless the draft
    is still as the person saw it, open, and not partly in Homebox."""
    marks = ", ".join("?" for _ in OPEN)
    return (
        "UPDATE drafts SET revision = NULL WHERE id = ? AND NOT (revision = ? "
        f"AND state IN ({marks}) AND {PARTLY} {extra})",
        (draft_id, revision, *OPEN, *params),
    )


async def _why_not_merged(
    db: Database, picks: list[tuple[DraftRow, int]], far: list[str]
) -> ApiError | None:
    marks = ", ".join("?" for _ in far)
    for draft, revision in picks:
        row = await db.fetchone(
            "SELECT state, revision FROM drafts WHERE id = ?",
            (draft.id,),
        )
        if row is None:
            return NOT_FOUND
        if row["revision"] != revision:
            return CHANGED
        partly = await db.fetchone(
            "SELECT 1 FROM save_steps WHERE draft_id = ? AND step = 'create' AND outcome = 'done'",
            (draft.id,),
        )
        if row["state"] not in OPEN or partly is not None:
            return ApiError(
                409, "draft_locked", "Only items not yet saved to Homebox can be merged."
            )
    busy = (
        await db.fetchone(
            f"SELECT 1 FROM drafts WHERE state = 'saving' AND group_id IN ({marks})", tuple(far)
        )
        if far
        else None
    )
    if busy is not None:
        return ApiError(409, "draft_locked", "An item with these photos is being saved. Wait.")
    return None


async def merge(
    db: Database,
    jobs: Jobs,
    keep: DraftRow,
    keep_rev: int,
    others: list[tuple[DraftRow, int]],
    *,
    homebox_url: str | None = None,
) -> Draft:
    """Fold `others` into `keep` in one transaction, or change nothing. `keep` keeps its values and
    quantity and fills its empty fields from the others, first to last. Photos of the others'
    groups, and every draft there, move to `keep`'s group. The others become `merged`."""
    picks = [(keep, keep_rev), *others]
    ids = [d.id for d, _ in picks]
    if len(set(ids)) != len(ids):
        raise ApiError(422, "bad_merge", "Pick each item once.")
    if any(d.session_id != keep.session_id for d, _ in picks):
        raise NOT_FOUND
    for _ in range(3):  # the duplicate check writes `checks` without a new revision
        now = await db.fetchall(
            "SELECT id, value, checks, revision FROM drafts "
            f"WHERE id IN ({', '.join('?' for _ in ids)})",
            tuple(ids),
        )
        by_id = {r["id"]: r for r in now}
        if len(by_id) != len(ids) or any(by_id[d.id]["revision"] != r for d, r in picks):
            raise await _why_not_merged(db, picks, []) or CHANGED
        value = json.loads(by_id[keep.id]["value"])
        checks = json.loads(by_id[keep.id]["checks"])
        for other, _ in others:
            theirs = json.loads(by_id[other.id]["value"])
            for name in (*FIELDS, "tags", "new_tags"):
                if not value.get(name) and theirs.get(name):
                    value[name] = theirs[name]
                    if name == "size" and "size_unconfirmed" in json.loads(
                        by_id[other.id]["checks"]
                    ):
                        checks = [*checks, "size_unconfirmed"]
        if value.get("size"):
            checks = [c for c in checks if c != "size_needed"]
        checks = [c for c in dict.fromkeys(checks) if c != "unchecked"] + ["unchecked"]
        stamped = utcnow()
        far = [d.group_id for d, _ in others if d.group_id != keep.group_id]
        far = list(dict.fromkeys(far))
        statements: list[tuple[str, tuple[Any, ...]]] = [
            _lock_check(keep.id, keep_rev, "AND checks = ?", (by_id[keep.id]["checks"],)),
            *(_lock_check(d.id, r) for d, r in others),
        ]
        marks = ", ".join("?" for _ in far)
        if far:
            statements += [
                (  # a draft being saved is saved from its group as it was: do not move it
                    "UPDATE drafts SET revision = NULL WHERE state = 'saving' "
                    f"AND group_id IN ({marks})",
                    tuple(far),
                ),
                (
                    "UPDATE drafts SET group_id = ?, touched_at = COALESCE(touched_at, ?), "
                    "position = position + (SELECT COALESCE(MAX(position) + 1, 0) FROM drafts "
                    "WHERE group_id = ?), revision = revision + 1, "
                    "state = CASE WHEN state = 'approved' THEN 'ready' ELSE state END, "
                    "approved_by = CASE WHEN state = 'approved' THEN NULL ELSE approved_by END, "
                    "approved_at = CASE WHEN state = 'approved' THEN NULL ELSE approved_at END, "
                    "approved_how = CASE WHEN state = 'approved' THEN NULL ELSE approved_how END "
                    f"WHERE group_id IN ({marks}) AND id != ?",
                    (keep.group_id, stamped, keep.group_id, *far, keep.id),
                ),
                (
                    f"UPDATE photos SET group_id = ? WHERE group_id IN ({marks})",
                    (keep.group_id, *far),
                ),
            ]
        statements += [
            (
                "UPDATE drafts SET state = 'merged', touched_at = ?, revision = revision + 1, "
                "approved_by = NULL, approved_at = NULL, approved_how = NULL, problem = NULL "
                f"WHERE id IN ({', '.join('?' for _ in others)})",
                (stamped, *(d.id for d, _ in others)),
            ),
            (
                "UPDATE drafts SET value = ?, checks = ?, checked_rev = NULL, state = 'ready', "
                "approved_by = NULL, approved_at = NULL, approved_how = NULL, problem = NULL, "
                "revision = revision + 1, touched_at = ? WHERE id = ?",
                (json.dumps(value), json.dumps(checks), stamped, keep.id),
            ),
        ]
        try:
            await db.execute_atomic(statements)
        except sqlite3.IntegrityError:
            refusal = await _why_not_merged(db, picks, far)
            if refusal is not None:
                raise refusal from None
            continue
        for gid in (keep.group_id, *far):
            try:
                await jobs.touch(gid)
            except Exception as exc:  # the groups are changed; a read looks again later
                log.warning("could not queue a reading: %s", type(exc).__name__)
        return await _fresh(db, keep.id, homebox_url)
    raise CHANGED


async def split(
    db: Database, draft: DraftRow, revision: int, *, homebox_url: str | None = None
) -> Draft:
    """ "Split off one": a copy beside this draft, without its serial number and size, quantity 1.
    A fastener must be given a size."""
    value = json.loads(draft.value)
    value |= {"serial_number": "", "size": "", "quantity": 1}
    checks = ["unchecked"]
    if "assortment" in draft.checks:
        checks.append("assortment")
    elif is_fastener(str(value.get("name", ""))):
        checks.append("size_needed")
    made, stamped = str(uuid4()), utcnow()
    try:
        await db.execute_atomic(
            [
                (
                    "UPDATE drafts SET revision = NULL WHERE id = ? "
                    "AND NOT (revision = ? AND state != 'merged')",
                    (draft.id, revision),
                ),
                (
                    "UPDATE drafts SET position = position + 1 WHERE group_id = ? AND position > "
                    "(SELECT position FROM drafts WHERE id = ?)",
                    (draft.group_id, draft.id),
                ),
                (
                    "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, "
                    "value, photo_id, box, crop, checks, touched_at, created_at) "
                    "SELECT ?, session_id, group_id, NULL, position + 1, NULL, ?, photo_id, box, "
                    "crop, ?, ?, ? FROM drafts WHERE id = ?",
                    (made, json.dumps(value), json.dumps(checks), stamped, stamped, draft.id),
                ),
            ]
        )
    except sqlite3.IntegrityError:
        row = await db.fetchone("SELECT state, revision FROM drafts WHERE id = ?", (draft.id,))
        if row is None or row["state"] == "merged":
            raise NOT_FOUND from None
        raise CHANGED from None
    return await _fresh(db, made, homebox_url)
