"""Receipts as the person sees them. Every read starts from `own_receipt`: a receipt belongs to
the person whose Paperless token found it, and anyone else gets the same 404 as for no receipt."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from whatsit.documents.fields import current_value
from whatsit.documents.proposals import proposals
from whatsit.documents.schema import (
    LineItem,
    MatchResult,
    Proposal,
    Receipt,
    ReceiptLine,
    ReceiptList,
    ReceiptSummary,
)
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError, HomeboxNotFound, is_place
from whatsit.paperless_client import detail_link
from whatsit.schemas import User

NOT_FOUND = ApiError(404, "not_found", "Not found")
STALE = ApiError(409, "stale", "This receipt changed. Reload and try again.")
SAVED_DAYS = 30
SHOWN = "('queued', 'matching', 'ready', 'failed', 'saving', 'saved')"


async def own_receipt(db: Any, user: User, receipt_id: str) -> Any:
    """The row, or 404 for someone else's, a missing one, and one with nothing matched."""
    row = await db.fetchone(
        "SELECT * FROM receipts WHERE id = ? AND user_id = ? AND state != 'nothing'",
        (receipt_id, user.id),
    )
    if row is None:
        raise NOT_FOUND
    return row


def _link(state: Any, row: Any) -> str:
    return row["link_url"] or detail_link(state.settings.get().paperless_url or "", row["doc_id"])


async def receipt_list(state: Any, user: User) -> ReceiptList:
    since = (datetime.now(UTC) - timedelta(days=SAVED_DAYS)).isoformat()
    rows = await state.db.fetchall(
        f"SELECT r.*, (SELECT COUNT(*) FROM receipt_lines l WHERE l.receipt_id = r.id) AS total, "
        "(SELECT COUNT(*) FROM receipt_lines l WHERE l.receipt_id = r.id "
        "AND l.item_id IS NOT NULL) AS matched FROM receipts r "
        f"WHERE r.user_id = ? AND r.state IN {SHOWN} "
        "AND (r.state != 'saved' OR r.saved_at >= ?) ORDER BY r.created_at DESC, r.id",
        (user.id, since),
    )
    choices = await state.db.fetchone(
        "SELECT problem FROM document_choices WHERE user_id = ?", (user.id,)
    )
    return ReceiptList(
        receipts=[
            ReceiptSummary(**_head(state, r), matched=r["matched"], total=r["total"]) for r in rows
        ],
        checking=state.documents.checking(user.id),
        problem=choices["problem"] if choices else None,
    )


def _head(state: Any, row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "doc_id": row["doc_id"],
        "title": row["title"],
        "created": row["created"],
        "sender": row["sender"],
        "link": _link(state, row),
        "state": row["state"],
        "revision": row["revision"],
        "problem": row["problem"],
        "saved_at": row["saved_at"],
    }


async def _read_items(state: Any, user: User, collection: str, ids: set[str]) -> dict[str, dict]:
    """Each matched item, read now. Whatever cannot be read is left out: the review still shows."""
    if not ids:
        return {}
    try:
        await state.memberships.require(user, collection)
        client = await state.memberships.client(user, collection)
    except ApiError:
        return {}

    async def one(item_id: str) -> tuple[str, dict | None]:
        try:
            return item_id, await client.item(item_id)
        except HomeboxNotFound:
            return item_id, None
        except HomeboxError:
            return item_id, None

    return {k: v for k, v in await asyncio.gather(*(one(i) for i in sorted(ids))) if v}


async def receipt_view(state: Any, user: User, receipt_id: str, *, fresh: bool) -> Receipt:
    """`fresh` reads each matched item now, so a field's `current` is what Homebox has."""
    row = await own_receipt(state.db, user, receipt_id)
    return await _view(state, user, row, fresh=fresh)


async def _view(state: Any, user: User, row: Any, *, fresh: bool) -> Receipt:
    lines = await state.db.fetchall(
        "SELECT * FROM receipt_lines WHERE receipt_id = ? ORDER BY position", (row["id"],)
    )
    result = MatchResult.model_validate_json(row["result"]) if row["result"] else None
    items: dict[str, dict] = {}
    if fresh:
        wanted = {ln["item_id"] for ln in lines if ln["item_id"]}
        items = await _read_items(state, user, row["collection_id"], wanted)
    seen: set[str] = set()
    out = []
    for ln in lines:
        item_id = ln["item_id"]
        shared = item_id is not None and item_id in seen
        if item_id:
            seen.add(item_id)
        out.append(_line(ln, row, result, items.get(item_id or ""), shared))
    return Receipt(**_head(state, row), lines=out)


def _line(ln: Any, row: Any, result: MatchResult | None, item: dict | None, shared: bool):
    replace = set(json.loads(ln["replace_fields"]))
    shown: list[Proposal] = []
    if ln["item_id"] and result is not None:
        for field, value in proposals(
            result, row["created"], row["sender"], ln["unit_price"]
        ).items():
            current = current_value(item, field) if item is not None else None
            shown.append(
                Proposal(field=field, value=value, current=current, replace=field in replace)
            )
    done = ln["linked_at"] is not None and ln["filled_at"] is not None
    return ReceiptLine(
        id=ln["id"],
        text=ln["text"],
        quantity=ln["quantity"],
        unit_price=ln["unit_price"],
        item=LineItem(id=ln["item_id"], name=ln["item_name"] or "") if ln["item_id"] else None,
        reason=ln["reason"],
        proposals=shown,
        shared=shared,
        state="failed" if ln["problem"] else "saved" if done else "waiting",
        problem=ln["problem"],
    )


# -- changes -----------------------------------------------------------------------------------


async def _bump(db: Any, rid: str, revision: int, states: tuple[str, ...]) -> None:
    """Add one to the revision, only if it is still `revision` and the state allows."""
    marks = ", ".join("?" for _ in states)
    got = await db.fetchall(
        "UPDATE receipts SET revision = revision + 1 "
        f"WHERE id = ? AND revision = ? AND state IN ({marks}) RETURNING id",
        (rid, revision, *states),
    )
    if got:
        return
    now = await db.fetchone("SELECT revision FROM receipts WHERE id = ?", (rid,))
    if now is None:
        raise NOT_FOUND
    if now["revision"] != revision:
        raise STALE
    raise ApiError(409, "not_changeable", "This receipt can't be changed now.")


async def change_line(
    state: Any, user: User, receipt_id: str, line_id: str, revision: int,
    item_id: str | None, replace: list[str],
) -> Receipt:  # fmt: skip
    db = state.db
    row = await own_receipt(db, user, receipt_id)
    line = await db.fetchone(
        "SELECT id FROM receipt_lines WHERE id = ? AND receipt_id = ?", (line_id, receipt_id)
    )
    if line is None:
        raise NOT_FOUND
    if row["revision"] != revision:
        raise STALE
    if row["state"] != "ready":
        raise ApiError(409, "not_changeable", "This receipt can't be changed now.")
    name = None
    if item_id is not None:
        name = await _item_name(state, user, row["collection_id"], item_id)
    await _bump(db, receipt_id, revision, ("ready",))
    await db.execute(
        "UPDATE receipt_lines SET item_id = ?, item_name = ?, replace_fields = ? "
        "WHERE id = ? AND receipt_id = ? "
        "AND EXISTS (SELECT 1 FROM receipts WHERE id = ? AND state = 'ready')",
        (item_id, name, json.dumps(sorted(set(replace))), line_id, receipt_id, receipt_id),
    )
    return await receipt_view(state, user, receipt_id, fresh=True)


async def _item_name(state: Any, user: User, collection: str, item_id: str) -> str:
    """The name of an item (not a place) of the receipt's collection, read with the owner's key."""
    not_item = ApiError(422, "not_an_item", "That isn't an item in this collection.")
    await state.memberships.require(user, collection)
    client = await state.memberships.client(user, collection)
    try:
        found = await client.item(item_id)
    except HomeboxNotFound:
        raise not_item from None
    except HomeboxError as exc:
        raise await state.memberships.translate(user, collection, exc) from None
    if is_place(found):
        raise not_item
    name = found.get("name")
    return name.strip()[:200] if isinstance(name, str) else ""


async def dismiss(state: Any, user: User, receipt_id: str, revision: int) -> Receipt:
    row = await own_receipt(state.db, user, receipt_id)
    if row["state"] != "dismissed":
        await _bump(state.db, receipt_id, revision, ("queued", "matching", "ready", "failed"))
        await state.db.execute(
            "UPDATE receipts SET state = 'dismissed' WHERE id = ? AND state IN "
            "('queued', 'matching', 'ready', 'failed')",
            (receipt_id,),
        )
    return await receipt_view(state, user, receipt_id, fresh=False)


async def retry(state: Any, user: User, receipt_id: str) -> Receipt:
    """A document that failed to match is matched again from the start."""
    row = await own_receipt(state.db, user, receipt_id)
    if row["state"] == "failed" and row["result"] is None:
        await state.db.execute(
            "UPDATE receipts SET state = 'queued', attempts = 0, problem = NULL "
            "WHERE id = ? AND state = 'failed'",
            (receipt_id,),
        )
        state.documents.wake()
    elif row["state"] != "queued":
        raise ApiError(409, "not_changeable", "This receipt can't be tried again now.")
    return await receipt_view(state, user, receipt_id, fresh=False)
