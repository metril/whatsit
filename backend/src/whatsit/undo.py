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
from whatsit.drafts import CAN_UNDO, CAN_UNDO_WHERE, CHANGED, _fresh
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
    row = await db.fetchone(
        f"SELECT d.saved_item, {CAN_UNDO}, EXISTS (SELECT 1 FROM photos p "
        "WHERE p.group_id = d.group_id AND p.purged_at IS NOT NULL) AS purged "
        "FROM drafts d WHERE d.id = ?",
        (draft.id,),
    )
    if row is None or not row["can_undo"] or draft.homebox_id is None:
        raise PURGED if row is not None and row["purged"] and draft.state == "saved" else CANNOT
    claimed = await db.fetchone(  # one statement: still undoable, and nobody else has it
        "UPDATE drafts AS d SET undoing_at = ? WHERE d.id = ? AND d.revision = ? "
        f"AND d.undoing_at IS NULL AND {CAN_UNDO_WHERE} RETURNING id",
        (utcnow(), draft.id, revision),
    )
    if claimed is None:
        purged = await db.fetchone(
            "SELECT 1 FROM photos WHERE group_id = ? AND purged_at IS NOT NULL", (draft.group_id,)
        )
        raise PURGED if purged is not None and draft.state == "saved" else CANNOT
    try:
        client = await memberships.client(user, draft.collection_id)
        try:
            now = snapshot(await client.item(draft.homebox_id))
        except HomeboxNotFound:
            now = None  # it is gone already
        if now is not None:
            seen = changes(json.loads(row["saved_item"]), now)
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
        when = utcnow()
        done = await db.fetchone(
            "UPDATE drafts SET state = 'ready', homebox_id = NULL, saved_item = NULL, "
            "approved_by = NULL, approved_at = NULL, approved_how = NULL, undone_at = ?, "
            "touched_at = ?, revision = revision + 1, undoing_at = NULL WHERE id = ? "
            "AND revision = ? AND state = 'saved' RETURNING id",
            (when, when, draft.id, revision),
        )
    finally:
        await db.execute("UPDATE drafts SET undoing_at = NULL WHERE id = ?", (draft.id,))
    if done is None:
        raise CHANGED
    await db.execute("DELETE FROM save_steps WHERE draft_id = ?", (draft.id,))
    await db.execute("DELETE FROM labels WHERE draft_id = ?", (draft.id,))
    await db.execute(  # a design waiting for the old row must not meet the next one
        "UPDATE jobs SET state = 'superseded', finished_at = ? "
        "WHERE kind = 'label' AND draft_id = ? AND state = 'queued'",
        (when, draft.id),
    )
    return await _fresh(db, draft.id, homebox_url)
