"""What a session's drafts look like right now: what the AI found, what people made by hand, and
how far each group's reading has got."""

import json
from typing import Any
from uuid import uuid4

from whatsit.db import Database, utcnow
from whatsit.jobs import YOUNG, in_order, version_of
from whatsit.schemas import Draft, DraftsOut, GroupAi, Tag
from whatsit.sessions import GroupRow, SessionRow
from whatsit.spending import stamp

FIELDS = ("name", "description", "manufacturer", "model_number", "serial_number", "size", "notes")


def draft_of(row: Any) -> Draft:
    value = json.loads(row["value"])
    return Draft(
        id=row["id"],
        group_id=row["group_id"],
        by="person" if row["job_id"] is None else "ai",
        **{f: str(value.get(f, "")) for f in FIELDS},
        quantity=int(value.get("quantity", 1)),
        tags=[Tag(**t) for t in value.get("tags", [])],
        photo_id=row["photo_id"],
        box=None if row["box"] is None else tuple(json.loads(row["box"])),
        checks=json.loads(row["checks"]),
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
        "VALUES (?, ?, ?, NULL, ?, NULL, ?, NULL, NULL, '[]', ?, ?)",
        (made, group.session_id, group.id, row["next"], value, now, now),
    )
    saved = await db.fetchone("SELECT * FROM drafts WHERE id = ?", (made,))
    return draft_of(saved)


async def drafts_view(db: Database, jobs, session: SessionRow) -> DraftsOut:
    photos = await db.fetchall(
        "SELECT id, group_id, sha256, state, uploaded_by, seq, taken_at, deleted_at "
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
        "WHERE g.session_id = ? ORDER BY j.created_at, j.rowid",
        (session.id,),
    ):
        job_rows.setdefault(j["group_id"], []).append(j)
    draft_rows = await db.fetchall(
        "SELECT d.* FROM drafts d JOIN photo_groups g ON g.id = d.group_id "
        "WHERE d.session_id = ? ORDER BY g.created_at, d.group_id, d.position, d.created_at, d.id",
        (session.id,),
    )
    paused = jobs.gate()
    old = stamp(jobs.now() - YOUNG)
    groups: dict[str, GroupAi] = {}
    shown: dict[str, str | None] = {}
    for gid in sorted(set(ready) | unready):
        mine = job_rows.get(gid, [])
        version = version_of(in_order(ready[gid])) if gid in ready else None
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
        draft_of(d)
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
