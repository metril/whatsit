"""The collection's tags for the prompt: saved for ten minutes, never a reason to wait."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError, HomeboxNotFound
from whatsit.schemas import Tag, User

log = logging.getLogger(__name__)

FRESH = timedelta(minutes=10)
GIVE_UP_S = 5.0
MAX_TAGS = 200


def _now() -> datetime:
    return datetime.now(UTC)


async def saved(db, collection_id: str) -> tuple[list[Tag], datetime] | None:
    row = await db.fetchone(
        "SELECT tags, fetched_at FROM collection_tags WHERE collection_id = ?", (collection_id,)
    )
    if row is None:
        return None
    try:
        tags = [Tag(**t) for t in json.loads(row["tags"])]
        return tags, datetime.fromisoformat(row["fetched_at"])
    except (ValueError, TypeError):
        return None


async def tags_for(
    app_state,
    user: User,
    collection_id: str,
    *,
    clock: Callable[[], datetime] = _now,
    timeout: float = GIVE_UP_S,
    for_ai: bool = True,
) -> list[Tag] | None:
    """None when no list is sent (the AI's setting is off, not a member, or trouble with nothing
    saved); a list, perhaps empty, otherwise. Never raises. `for_ai=False` is for people picking
    tags: the AI's tag setting does not apply. Homebox trouble: the saved list."""
    try:
        if for_ai and not app_state.settings.get().ai_send_tags:
            return None
        try:
            async with asyncio.timeout(timeout):
                await app_state.memberships.require(user, collection_id)
        except (TimeoutError, ApiError):  # not known to be a member: no tags, saved or not
            return None
        try:
            async with asyncio.timeout(timeout):
                return await _ask(app_state, user, collection_id, clock)
        except TimeoutError:
            pass
        except ApiError:
            return None
        except HomeboxNotFound:
            return None
        except HomeboxError:
            pass
        old = await saved(app_state.db, collection_id)
        return old[0] if old else None
    except Exception:
        log.warning("tags could not be read for the prompt", exc_info=False)
        return None


async def _ask(app_state, user: User, collection_id: str, clock) -> list[Tag]:
    old = await saved(app_state.db, collection_id)
    if old and timedelta(0) <= clock() - old[1] < FRESH:
        return old[0]
    client = await app_state.memberships.client(user, collection_id)
    try:
        found = await client.tags()
    except HomeboxNotFound:
        found = []
    tags = sorted(found, key=lambda t: (t.name.casefold(), t.id))[:MAX_TAGS]
    await app_state.db.execute(
        "INSERT INTO collection_tags (collection_id, tags, fetched_at) VALUES (?, ?, ?) "
        "ON CONFLICT(collection_id) DO UPDATE SET tags = excluded.tags, "
        "fetched_at = excluded.fetched_at",
        (collection_id, json.dumps([t.model_dump() for t in tags]), clock().isoformat()),
    )
    return tags
