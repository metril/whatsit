"""What each person follows in Paperless. Matching is off until a tag or type is chosen."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from whatsit.db import Database
from whatsit.documents.schema import Choices, ChoicesIn, Named
from whatsit.errors import ApiError
from whatsit.paperless_client import REFUSED, Paperless, PaperlessError, PaperlessRefused
from whatsit.schemas import User

FIRST_LOOK_DAYS = 90
# A row is only written while the person still has a token: a disconnect that lands in between
# must not be undone by a late write.
_STILL_CONNECTED = "EXISTS (SELECT 1 FROM users WHERE id = ? AND paperless_token IS NOT NULL)"


async def paperless_for(state: Any, user_id: int) -> Paperless | None:
    """A client for the person's own token, or None when they or the server are not set up. The
    token is decrypted here and goes nowhere else."""
    url = state.settings.get().paperless_url
    row = await state.db.fetchone("SELECT paperless_token FROM users WHERE id = ?", (user_id,))
    if not url or row is None or row["paperless_token"] is None:
        return None
    return Paperless(url, state.box.decrypt(row["paperless_token"]))


async def _row(db: Database, user_id: int) -> Any:
    return await db.fetchone("SELECT * FROM document_choices WHERE user_id = ?", (user_id,))


async def get_choices(state: Any, user: User) -> Choices:
    client = await paperless_for(state, user.id)
    if client is None:
        return Choices(connected=False)
    row = await _row(state.db, user.id)
    tags: list[Named] = []
    types: list[Named] = []
    refused = unreachable = False
    try:
        tags, types = await client.tags(), await client.types()
    except PaperlessRefused:
        refused = True
        await state.db.execute(
            "INSERT INTO document_choices (user_id, problem) SELECT ?, ? WHERE "
            + _STILL_CONNECTED
            + " ON CONFLICT (user_id) DO UPDATE SET problem = excluded.problem",
            (user.id, REFUSED, user.id),
        )
        row = await _row(state.db, user.id)
    except PaperlessError:
        unreachable = True  # the lists stay empty; what was chosen is still shown
    return _shown(row, tags, types, REFUSED if refused else None, unreachable)


def _shown(
    row: Any, tags: list[Named], types: list[Named], problem: str | None, unreachable: bool
) -> Choices:
    return Choices(
        connected=True,
        collection_id=row["collection_id"] if row else None,
        tag_ids=json.loads(row["tag_ids"]) if row else [],
        type_ids=json.loads(row["type_ids"]) if row else [],
        tags=tags,
        types=types,
        checked_at=row["checked_at"] if row else None,
        problem=problem or (row["problem"] if row else None),
        unreachable=unreachable,
    )


async def set_choices(state: Any, user: User, body: ChoicesIn) -> Choices:
    client = await paperless_for(state, user.id)
    if client is None:
        raise ApiError(409, "not_connected", "Connect Paperless under Connections first.")
    collection = await state.memberships.require(user, body.collection_id)
    tag_ids = sorted(set(body.tag_ids))
    type_ids = sorted(set(body.type_ids))
    # Nothing chosen means nothing to follow; the first look reaches back 90 days.
    unchanged = await state.db.fetchall(  # same choices again: only the problem is cleared
        "UPDATE document_choices SET problem = NULL WHERE user_id = ? AND collection_id = ? "
        "AND tag_ids = ? AND type_ids = ? AND " + _STILL_CONNECTED + " RETURNING user_id",
        (user.id, collection.id, json.dumps(tag_ids), json.dumps(type_ids), user.id),
    )
    if unchanged:
        return await get_choices(state, user)
    cursor = None
    if tag_ids or type_ids:
        cursor = (datetime.now(UTC) - timedelta(days=FIRST_LOOK_DAYS)).isoformat()
    await state.db.execute_atomic(
        [
            (  # waiting documents were queued under the old choices: the new look finds them again
                "DELETE FROM receipts WHERE user_id = ? AND (state IN ('queued', 'matching') "
                "OR (state = 'failed' AND approved_at IS NULL))",
                (user.id,),
            ),
            (
                "INSERT INTO document_choices (user_id, collection_id, tag_ids, type_ids, cursor, "
                "problem) SELECT ?, ?, ?, ?, ?, NULL WHERE "
                + _STILL_CONNECTED
                + " ON CONFLICT (user_id) DO UPDATE SET "
                "collection_id = excluded.collection_id, tag_ids = excluded.tag_ids, "
                "type_ids = excluded.type_ids, cursor = excluded.cursor, problem = NULL",
                (
                    user.id,
                    collection.id,
                    json.dumps(tag_ids),
                    json.dumps(type_ids),
                    cursor,
                    user.id,
                ),
            ),
        ]
    )
    return await get_choices(state, user)


async def forget_documents(db: Database, user_id: int) -> list[tuple[str, tuple[Any, ...]]]:
    """For the transaction that ends a connection: choices go, and so do receipts not yet saved
    (their lines go with them). Saved receipts are history, and one still saving may have changed
    Homebox already: it stays until a token is back to finish or fail it."""
    return [
        ("DELETE FROM document_choices WHERE user_id = ?", (user_id,)),
        ("DELETE FROM receipts WHERE user_id = ? AND state NOT IN ('saved', 'saving')", (user_id,)),
    ]
