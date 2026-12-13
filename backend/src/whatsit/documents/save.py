"""Approving a receipt: a link to the Paperless document on each matched item, and its purchase and
warranty fields filled where they are empty (or where the person ticked "replace").

The only documents code that writes to Homebox, and only `save_receipt` does, after `approve`.
Every step of every line has a timestamp, so a retry, an outage or a restart goes on from the first
step not done and never makes a second link. Imports nothing from `ai`, `jobs`, `spending`, the
checker or matching: saving never reads AI state."""

import json
import logging
from typing import Any

from whatsit.db import utcnow
from whatsit.documents.fields import HOMEBOX, current_value
from whatsit.documents.proposals import proposals
from whatsit.documents.receipts import own_receipt, receipt_view
from whatsit.documents.schema import DocField, MatchResult, Receipt
from whatsit.errors import ApiError
from whatsit.homebox_client import (
    HomeboxError,
    HomeboxNotFound,
    HomeboxUnavailable,
)
from whatsit.paperless_client import detail_link
from whatsit.schemas import User
from whatsit.users import get_user

log = logging.getLogger(__name__)

LINK_NOT_KEPT = "Homebox didn't keep the link. Try again."
ITEM_GONE = "This item is no longer in Homebox."
NO_ACCESS = "You no longer have access to this collection. Reconnect Homebox and try again."
WAITING = "Homebox couldn't be reached. Trying again by itself."
GAVE_UP = "Homebox didn't answer. Try again."
SAVE_TRIES = 3
SOME_FAILED = "Some items couldn't be updated. Try again."
KIND = {
    "receipt": "receipt",
    "invoice": "receipt",
    "warranty": "warranty",
    "manual": "manual",
    "other": "attachment",
}
_running: set[str] = set()  # receipts being saved right now in this process


def fill(current: dict, proposed: dict[DocField, str], replace: set[DocField]) -> dict:
    """The Homebox changes: a proposed field is written when the item's is empty or ticked."""
    changes: dict[str, Any] = {}
    for field, value in proposed.items():
        have = current_value(current, field)
        if have is not None and (field not in replace or have == value):
            continue
        changes[HOMEBOX[field]] = float(value) if field == "purchase_price" else value
    return changes


class _NotKept(Exception):
    """Homebox answered the link and does not list it."""


def _frozen_link(state: Any, doc_id: int) -> str | None:
    """The address written to Homebox, kept as it was at approval. None when there is none."""
    base = state.settings.get().paperless_url
    return detail_link(base, doc_id) if base else None


def has_link(item: dict, url: str) -> bool:
    rows = item.get("attachments")
    if not isinstance(rows, list):
        return False
    return any(isinstance(r, dict) and r.get("path") == url for r in rows)


async def approve(
    state: Any, user: User, receipt_id: str, revision: int, request_id: str
) -> Receipt:
    row = await own_receipt(state.db, user, receipt_id)
    await state.memberships.require(user, row["collection_id"])
    if row["request_id"] == request_id and row["state"] in ("saving", "saved", "failed"):
        pass  # the same press again: it is saved once
    else:
        if row["state"] != "ready":
            raise ApiError(409, "not_changeable", "This receipt can't be approved now.")
        if row["revision"] != revision:
            raise ApiError(409, "stale", "This receipt changed. Reload and try again.")
        matched = await state.db.fetchone(
            "SELECT COUNT(*) AS n FROM receipt_lines WHERE receipt_id = ? AND item_id IS NOT NULL",
            (receipt_id,),
        )
        if not matched["n"]:
            raise ApiError(422, "nothing_matched", "Choose an item for at least one line first.")
        got = await state.db.fetchall(
            "UPDATE receipts SET state = 'saving', revision = revision + 1, request_id = ?, "
            "approved_at = ?, link_url = ?, problem = NULL, attempts = 0 "
            "WHERE id = ? AND revision = ? AND state = 'ready' RETURNING id",
            (
                request_id,
                utcnow(),
                _frozen_link(state, row["doc_id"]),
                receipt_id,
                revision,
            ),
        )
        if not got:
            raise ApiError(409, "stale", "This receipt changed. Reload and try again.")
    await save_receipt(state, receipt_id)
    return await receipt_view(state, user, receipt_id, fresh=False)


async def retry_save(state: Any, user: User, receipt_id: str) -> Receipt:
    """A receipt that failed at saving (or is still saving) goes on from where it stopped."""
    row = await own_receipt(state.db, user, receipt_id)
    await state.memberships.require(user, row["collection_id"])
    moved = await state.db.fetchall(
        "UPDATE receipts SET state = 'saving', problem = NULL, attempts = 0, "
        "revision = revision + 1 WHERE id = ? AND state = 'failed' AND approved_at IS NOT NULL "
        "RETURNING id",
        (receipt_id,),
    )
    if moved:  # only a receipt that was failed: a save running now keeps the problems it wrote
        await state.db.execute(
            "UPDATE receipt_lines SET problem = NULL WHERE receipt_id = ?", (receipt_id,)
        )
    await save_receipt(state, receipt_id)
    return await receipt_view(state, user, receipt_id, fresh=False)


async def save_receipt(state: Any, receipt_id: str) -> None:
    """Each matched line, in order: read the item, fill it, link it. An item on two lines is
    handled once. A lost item fails its line; Homebox being away leaves the receipt `saving`."""
    if receipt_id in _running:
        return
    _running.add(receipt_id)
    try:
        db = state.db
        row = await db.fetchone(
            "SELECT * FROM receipts WHERE id = ? AND state = 'saving'", (receipt_id,)
        )
        if row is None or not row["result"]:
            return
        user = await get_user(db, row["user_id"])
        collection = row["collection_id"]
        try:
            if user is None:
                raise ApiError(404, "not_found", "Not found")
            await state.memberships.require(user, collection)
            client = await state.memberships.client(user, collection)
        except ApiError as exc:
            if exc.status >= 500:
                return await _stalled(db, receipt_id)  # Homebox could not be asked
            return await _end(db, receipt_id, NO_ACCESS)
        result = MatchResult.model_validate_json(row["result"])
        url = row["link_url"] or detail_link(  # older rows have none: the current address
            state.settings.get().paperless_url or "", row["doc_id"]
        )
        title = row["title"].strip()
        kind = KIND[result.kind]
        rows = await db.fetchall(
            "SELECT * FROM receipt_lines WHERE receipt_id = ? AND item_id IS NOT NULL "
            "ORDER BY position",
            (receipt_id,),
        )
        handled: dict[str, str | None] = {}  # item id -> None when done, else the problem
        for line in rows:
            item_id = line["item_id"]
            if item_id in handled:
                await _mark(db, line["id"], handled[item_id])
                continue
            problem: str | None = None
            try:
                current = await client.item(item_id)
                if line["filled_at"] is None:
                    proposed = proposals(result, row["created"], row["sender"], line["unit_price"])
                    changes = fill(current, proposed, set(json.loads(line["replace_fields"])))
                    if changes:
                        await client.update_item(item_id, current, changes)
                    await db.execute(
                        "UPDATE receipt_lines SET filled_at = ? WHERE id = ?",
                        (utcnow(), line["id"]),
                    )
                if line["linked_at"] is None:
                    if not has_link(current, url):
                        await client.attach_link(item_id, title, url, kind)
                        if not has_link(await client.item(item_id), url):
                            raise _NotKept
                    await db.execute(
                        "UPDATE receipt_lines SET linked_at = ? WHERE id = ?",
                        (utcnow(), line["id"]),
                    )
            except _NotKept:
                problem = LINK_NOT_KEPT
            except HomeboxNotFound:
                problem = ITEM_GONE
            except HomeboxUnavailable:
                return await _stalled(db, receipt_id)
            except HomeboxError as exc:
                problem = (await state.memberships.translate(user, collection, exc)).message
            handled[item_id] = problem
            if problem:
                await _mark(db, line["id"], problem)
        left = await db.fetchone(
            "SELECT COUNT(*) AS n FROM receipt_lines WHERE receipt_id = ? AND item_id IS NOT NULL "
            "AND (linked_at IS NULL OR filled_at IS NULL)",
            (receipt_id,),
        )
        await _end(db, receipt_id, SOME_FAILED if left["n"] else None)
    finally:
        _running.discard(receipt_id)


async def _mark(db: Any, line_id: str, problem: str | None) -> None:
    """A line takes the outcome of the item's first line: done, or the same problem."""
    now = utcnow()
    await db.execute(
        "UPDATE receipt_lines SET problem = ?, filled_at = CASE WHEN ? THEN COALESCE(filled_at, ?) "
        "ELSE filled_at END, linked_at = CASE WHEN ? THEN COALESCE(linked_at, ?) ELSE linked_at "
        "END WHERE id = ?",
        (problem, problem is None, now, problem is None, now, line_id),
    )


async def _end(db: Any, receipt_id: str, problem: str | None) -> None:
    await db.execute(
        "UPDATE receipts SET state = ?, problem = ?, saved_at = ? "
        "WHERE id = ? AND state = 'saving'",
        ("failed" if problem else "saved", problem, None if problem else utcnow(), receipt_id),
    )


async def _stalled(db: Any, receipt_id: str) -> None:
    """Homebox did not answer: say so, stay `saving` for the next round, and after the third
    try fail the receipt so that Retry and Dismiss work on it."""
    await db.execute(
        "UPDATE receipts SET attempts = attempts + 1, "
        "state = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE state END, "
        "problem = CASE WHEN attempts + 1 >= ? THEN ? ELSE ? END "
        "WHERE id = ? AND state = 'saving'",
        (SAVE_TRIES, SAVE_TRIES, GAVE_UP, WAITING, receipt_id),
    )
