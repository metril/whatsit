"""Chats as stored: one person's, in one collection. Anyone else gets 404."""

import uuid
from typing import Any

from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.schemas import User

NOT_FOUND = ApiError(404, "not_found", "Not found")


async def new_chat(db: Any, user: User, collection_id: str) -> str:
    chat_id, now = str(uuid.uuid4()), utcnow()
    await db.execute(
        "INSERT INTO chats (id, user_id, collection_id, title, created_at, touched_at) "
        "VALUES (?, ?, ?, '', ?, ?)",
        (chat_id, user.id, collection_id, now, now),
    )
    return chat_id


async def own_chat(db: Any, user: User, chat_id: str, memberships: Any = None) -> Any:
    """The row, or 404 for someone else's (an admin's too) and a missing one. With `memberships`,
    the person must still be a member of the chat's collection."""
    row = await db.fetchone("SELECT * FROM chats WHERE id = ? AND user_id = ?", (chat_id, user.id))
    if row is None:
        raise NOT_FOUND
    if memberships is not None:
        await memberships.require(user, row["collection_id"])
    return row
