"""What a person sees of a tidy. Reads Homebox, writes only whatsit's own tables, and only for the
person who started the tidy: anyone else gets 404."""

import json
import sqlite3
from typing import Any

from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.find.shortlist import place_path, place_paths
from whatsit.homebox_client import HomeboxError, HomeboxNotFound
from whatsit.schemas import (
    TagPick,
    Tidy,
    TidyItem,
    TidyPlace,
    TidySuggestion,
    User,
)

NOT_FOUND = ApiError(404, "not_found", "Not found")
STALE = ApiError(409, "stale", "This item changed. Reload and try again.")
NOT_CHANGEABLE = ApiError(409, "not_changeable", "This item can't be changed now.")
NOT_FOR_CHAT = ApiError(
    422, "not_for_chat", "Suggestions from chat are ticked one at a time, never all at once."
)
REACHED = ApiError(
    409, "reached", "This may already be in Homebox. Check it, then mark it as saved."
)
NOT_AGAIN = ApiError(
    422, "not_for_chat", "Suggestions from chat can't be asked again. Ask in the chat."
)
SHOWN_TIDIES = 20
# result field -> where Homebox keeps it
KEYS = {"name": "name", "description": "description", "manufacturer": "manufacturer",
        "model_number": "modelNumber", "notes": "notes"}  # fmt: skip
ORDER = tuple(KEYS)
REVIEWED = ("ready",)  # states that carry suggestions to show


async def own_tidy(db: Any, user: User, tid: str) -> Any:
    """The row, or 404 for someone else's and a missing one."""
    row = await db.fetchone("SELECT * FROM tidies WHERE id = ? AND user_id = ?", (tid, user.id))
    if row is None:
        raise NOT_FOUND
    return row


async def _own_item(db: Any, user: User, tid: str, iid: str) -> tuple[Any, Any]:
    tidy = await own_tidy(db, user, tid)
    row = await db.fetchone(
        "SELECT * FROM tidy_items WHERE id = ? AND tidy_id = ? AND user_id = ?",
        (iid, tid, user.id),
    )
    if row is None:
        raise NOT_FOUND
    return tidy, row


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _empty(value: str | None) -> bool:
    return not (value or "").strip()


def _parent(item: dict) -> str | None:
    ref = item.get("parent")
    found = ref.get("id") if isinstance(ref, dict) else None
    return found if isinstance(found, str) else None


def unmatched(current: dict, intended: dict) -> list[str]:
    """What a save meant to change that Homebox does not hold now (empty: it all arrived).
    Tags only need to be there; others may have been added since."""
    out = []
    for f in ORDER:
        if KEYS[f] in intended["fields"]:
            if not _same(_text(current.get(KEYS[f])), _text(intended["fields"][KEYS[f]])):
                out.append(f)
    if not set(intended["added"]) <= set(_tag_ids(current)):
        out.append("tags")
    if intended["parent"] is not None and _parent(current) != intended["parent"]:
        out.append("place")
    return out


def _same(a: Any, b: Any) -> bool:
    return (a or "") == (b or "")


def _tag_ids(item: dict) -> list[str]:
    rows = item.get("tags")
    found = [t.get("id") for t in rows if isinstance(t, dict)] if isinstance(rows, list) else []
    return [t for t in found if isinstance(t, str)]


def intended_of(row: Any) -> dict | None:
    """What a save that did not finish meant to change, kept before it was sent."""
    kept = json.loads(row["before"]) if row["before"] else {}
    return kept.get("intended") if isinstance(kept, dict) else None


def _link(state: Any, item_id: str) -> str | None:
    url = (state.settings.get().homebox_url or "").rstrip("/")
    return f"{url}/item/{item_id}" if url else None


async def superseded(db: Any, row: Any) -> bool:
    """A set-aside or failed row whose record a newer save (or newer record) of the same item has
    replaced: marking it as saved would bring back an older change."""
    if row["state"] not in ("failed", "dismissed") or not intended_of(row):
        return False
    found = await db.fetchone(
        "SELECT 1 FROM tidy_items WHERE collection_id = ? AND item_id = ? AND rowid > "
        "(SELECT rowid FROM tidy_items WHERE id = ?) AND (state = 'saved' OR "
        "(state IN ('dismissed', 'failed') AND before IS NOT NULL))",
        (row["collection_id"], row["item_id"], row["id"]),
    )
    return found is not None


def _shown(
    state: Any, row: Any, item: dict | None, tree: list | None, old: bool = False
) -> TidyItem:
    """One item. `item` is what Homebox has now (None: not read, so what was seen is shown).
    `old`: a newer save replaced this row's record, so it is not offered as reached."""
    head = dict(
        id=row["id"],
        item_id=row["item_id"],
        name=row["name"],
        url=_link(state, row["item_id"]),
        revision=row["revision"],
        state=row["state"],
        problem=row["problem"],
        saved_at=row["saved_at"],
        applied=json.loads(row["applied"]) if row["applied"] else [],
    )
    meant = intended_of(row) if row["state"] != "saving" else None  # a live save is not lost
    if old:
        head["superseded"] = True
    elif meant:  # an unconfirmed save, in whatever state the row is now
        head["reached"] = item is not None and not unmatched(item, meant)
    if row["state"] not in REVIEWED or not row["result"]:
        return TidyItem(**head)
    result = json.loads(row["result"])
    seen = json.loads(row["seen"]) if row["seen"] else {}
    now_item = item
    reached = head.get("reached", False)
    suggestions = []
    for field in ORDER:
        said = result.get("fields", {}).get(field)
        if not said:
            continue
        key = KEYS[field]
        was = _text(seen.get(key))
        now = _text(now_item.get(key)) if now_item is not None else was
        suggestions.append(
            TidySuggestion(
                field=field,
                now=now,
                value=said["value"],
                reason=said["reason"],
                sure=said["sure"],
                fills=_empty(now),
                changed=now_item is not None and not reached and (now or "") != (was or ""),
            )
        )
    tags = [TagPick(**t) for t in result.get("tags", [])]
    place = None
    asked = result.get("place")
    if asked and tree is not None and now_item is not None:
        paths = place_paths(tree)
        place = TidyPlace(
            id=asked["id"],
            path=place_path(paths, {"location": {"id": asked["id"]}}),
            now=place_path(paths, now_item),
            reason=asked["reason"],
            changed=not reached and _parent(now_item) != seen.get("parent"),  # snapshot's `parent`
        )
    return TidyItem(**head, suggestions=suggestions, tags=tags, place=place)


async def _tidy(state: Any, tidy: Any, items: list[TidyItem]) -> Tidy:
    return Tidy(
        id=tidy["id"],
        collection_id=tidy["collection_id"],
        photos=bool(tidy["photos"]),
        places=bool(tidy["places"]),
        created_at=tidy["created_at"],
        items=items,
        origin=tidy["origin"],
        chat_id=tidy["chat_id"],
    )


async def tidy_view(state: Any, user: User, tid: str) -> Tidy:
    """A tidy and its items as last stored: no Homebox call, so no place and no `changed`."""
    tidy = await own_tidy(state.db, user, tid)
    await state.memberships.require(user, tidy["collection_id"])  # a removed member reads nothing
    return await _stored(state, tidy)


async def _stored(state: Any, tidy: Any) -> Tidy:
    rows = await state.db.fetchall(
        "SELECT * FROM tidy_items WHERE tidy_id = ? ORDER BY position", (tidy["id"],)
    )
    return await _tidy(
        state, tidy, [_shown(state, r, None, None, await superseded(state.db, r)) for r in rows]
    )


async def list_tidies(state: Any, user: User, cid: str) -> list[Tidy]:
    """This person's tidies in a collection, newest first. Only theirs: never a colleague's."""
    tidies = await state.db.fetchall(
        "SELECT * FROM tidies WHERE user_id = ? AND collection_id = ? "
        "ORDER BY created_at DESC, id LIMIT ?",
        (user.id, cid, SHOWN_TIDIES),
    )
    return [await _stored(state, t) for t in tidies]


async def item_view(state: Any, user: User, tid: str, iid: str, *, fresh: bool) -> TidyItem:
    """One item. `fresh` reads it from Homebox now, to mark what changed since the AI looked and
    which empty fields a suggestion fills, and to give place paths."""
    tidy, row = await _own_item(state.db, user, tid, iid)
    item, tree = None, None
    if fresh and ((row["state"] in REVIEWED and row["result"]) or intended_of(row) is not None):
        cid = tidy["collection_id"]
        try:
            await state.memberships.require(user, cid)
            client = await state.memberships.client(user, cid)
            item = await client.item(row["item_id"])
            if row["result"] and json.loads(row["result"]).get("place"):
                tree = await client.places()
        except HomeboxNotFound:
            item = tree = None  # gone: the stored suggestions still show
        except HomeboxError as exc:
            raise await state.memberships.translate(user, cid, exc) from None
    return _shown(state, row, item, tree, await superseded(state.db, row))


async def _bump(db: Any, iid: str, revision: int, states: tuple[str, ...], sets: str) -> None:
    """Move an item on, only if its revision is still `revision` and its state allows."""
    marks = ", ".join("?" for _ in states)
    got = await db.fetchall(
        f"UPDATE tidy_items SET revision = revision + 1, {sets} "
        f"WHERE id = ? AND revision = ? AND state IN ({marks}) RETURNING id",
        (iid, revision, *states),
    )
    if got:
        return
    now = await db.fetchone("SELECT revision FROM tidy_items WHERE id = ?", (iid,))
    if now is None:
        raise NOT_FOUND
    raise STALE if now["revision"] != revision else NOT_CHANGEABLE


async def _touch(db: Any, tid: str) -> None:
    await db.execute("UPDATE tidies SET touched_at = ? WHERE id = ?", (utcnow(), tid))


async def _refuse_if_reached(state: Any, user: User, tidy: Any, row: Any) -> None:
    """A row that holds an unconfirmed save keeps it while the change may be in Homebox. With no
    record nothing is read. With one, Homebox is read (and a failed read refuses: the record is
    protected); a change that is not there is a stale record and may go."""
    meant = intended_of(row)
    if not meant:
        return
    cid = tidy["collection_id"]
    try:
        await state.memberships.require(user, cid)
        client = await state.memberships.client(user, cid)
        current = await client.item(row["item_id"])
    except HomeboxNotFound:
        return
    except HomeboxError as exc:
        raise await state.memberships.translate(user, cid, exc) from None
    if not unmatched(current, meant):
        raise REACHED


async def again(state: Any, user: User, tid: str, iid: str, revision: int) -> TidyItem:
    """Ask the AI afresh: what it said and what it saw are dropped and the item is queued."""
    tidy, row = await _own_item(state.db, user, tid, iid)
    if tidy["origin"] == "chat":
        raise NOT_AGAIN  # the Tidier would replace what chat proposed with sure suggestions
    await _refuse_if_reached(state, user, tidy, row)
    try:
        await _bump(
            state.db, iid, revision, ("ready", "none", "failed", "dismissed"),
            "state = 'queued', attempts = 0, result = NULL, seen = NULL, problem = NULL, "
            "before = NULL",
        )  # fmt: skip
    except sqlite3.IntegrityError:  # the item is open in another tidy by now
        raise ApiError(409, "already_open", "That item is already being tidied.") from None
    await _touch(state.db, tid)
    if (tidier := getattr(state, "tidier", None)) is not None:
        tidier.wake()
    return await item_view(state, user, tid, iid, fresh=False)


async def dismiss(state: Any, user: User, tid: str, iid: str, revision: int) -> TidyItem:
    """Put an item aside. Saying so twice changes nothing."""
    tidy, row = await _own_item(state.db, user, tid, iid)
    if row["state"] != "dismissed":
        await _refuse_if_reached(state, user, tidy, row)
        await _bump(state.db, iid, revision, ("queued", "ready", "none", "failed"),
                    "state = 'dismissed'")  # fmt: skip
        await _touch(state.db, tid)
    return await item_view(state, user, tid, iid, fresh=False)
