"""Undo: take back an item whatsit made in Homebox, when nobody changed it since.

The only place that deletes in Homebox, and only an item that whatsit created (its `create` step
is done, the draft has no target). It uses the key of the person who pressed undo.

Before any Homebox call the draft is claimed (`undoing_at`) in one statement that also checks it
can still be undone. Clean-up never purges the photos of a claimed draft, and an undo whose claim
fails (the photos are already purged) deletes nothing. Every way out gives the claim back; the
start-up clears one that a crash left behind (the next undo then finds the item gone).
"""

import json
from typing import Any

from whatsit.db import Database, utcnow
from whatsit.drafts import CAN_UNDO_WHERE, CHANGED, _fresh
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxNotFound
from whatsit.saving import snapshot
from whatsit.schemas import Draft, User
from whatsit.sessions import DraftRow

WORDS = {
    "name": "name",
    "description": "description",
    "quantity": "quantity",
    "manufacturer": "maker",
    "modelNumber": "model",
    "serialNumber": "serial number",
    "notes": "notes",
    "locationId": "location",
    "archived": "archived",
    "parent": "place",
    "tags": "tags",
    "attachments": "photos",
    "fields": "custom fields",
}
CANNOT = ApiError(422, "cannot_undo", "This item cannot be taken back.")
RUNNING = ApiError(409, "undo_running", "This item is being taken back right now.")
INCOMPLETE = ApiError(
    409, "undo_incomplete", "The item was taken out of Homebox but this entry could not be updated."
)
PURGED = ApiError(422, "cannot_undo", "Its photos are only in Homebox now.")


def changes(saved: dict, now: dict) -> list[dict[str, Any]]:
    """What differs, field by field, in plain words (`saved` and `now` are snapshots)."""
    return [
        {"field": WORDS.get(key, key), "saved": saved.get(key), "now": now.get(key)}
        for key in WORDS
        if saved.get(key) != now.get(key)
    ]


async def undo(
    db: Database,
    memberships,
    draft: DraftRow,
    revision: int,
    anyway: bool,
    user: User,
    *,
    homebox_url: str | None = None,
) -> Draft:
    if draft.revision != revision:
        raise CHANGED
    if draft.homebox_id is None:
        raise CANNOT
    claimed = await db.fetchone(  # one statement: still undoable, and nobody else has it
        "UPDATE drafts AS d SET undoing_at = ? WHERE d.id = ? AND d.revision = ? "
        f"AND d.undoing_at IS NULL AND {CAN_UNDO_WHERE} RETURNING saved_item",
        (utcnow(), draft.id, revision),
    )
    if claimed is None:
        why = await db.fetchone(
            "SELECT d.undoing_at, EXISTS (SELECT 1 FROM photos p WHERE p.group_id = d.group_id "
            "AND p.purged_at IS NOT NULL) AS purged FROM drafts d WHERE d.id = ?",
            (draft.id,),
        )
        if why is not None and why["undoing_at"] is not None:
            raise RUNNING
        raise PURGED if why is not None and why["purged"] and draft.state == "saved" else CANNOT
    complete = deleted = False
    try:
        client = await memberships.client(user, draft.collection_id)
        try:
            now = snapshot(await client.item(draft.homebox_id))
        except HomeboxNotFound:
            now = None  # it is gone already
        if now is not None:
            seen = changes(json.loads(claimed["saved_item"]), now)
            if seen and not anyway:
                raise ApiError(
                    409,
                    "item_changed",
                    "Changed in Homebox since saving: " + ", ".join(c["field"] for c in seen) + ".",
                    {"changes": seen},
                )
            try:
                await client.delete_item(draft.homebox_id)
            except HomeboxNotFound:
                pass
        deleted = True  # from here the claim stays if the draft cannot be updated
        when = utcnow()
        done = await db.fetchone(
            "UPDATE drafts SET state = 'ready', homebox_id = NULL, saved_item = NULL, "
            "approved_by = NULL, approved_at = NULL, approved_how = NULL, undone_at = ?, "
            "touched_at = ?, revision = revision + 1, undoing_at = NULL WHERE id = ? "
            "AND state = 'saved' RETURNING id",  # the claim already pins the draft
            (when, when, draft.id),
        )
        complete = done is not None
    finally:
        if complete or not deleted:
            await db.execute("UPDATE drafts SET undoing_at = NULL WHERE id = ?", (draft.id,))
    if done is None:  # the item is gone: the claim stays, so no sweep purges its photos
        raise INCOMPLETE
    await db.execute("DELETE FROM save_steps WHERE draft_id = ?", (draft.id,))
    await db.execute("DELETE FROM labels WHERE draft_id = ?", (draft.id,))
    await db.execute(  # a design waiting for the old row must not meet the next one
        "UPDATE jobs SET state = 'superseded', finished_at = ? "
        "WHERE kind = 'label' AND draft_id = ? AND state = 'queued'",
        (when, draft.id),
    )
    return await _fresh(db, draft.id, homebox_url)
