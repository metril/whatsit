"""Approve and undo: the only tidy code that writes to Homebox, and only what a person ticked.

Approving sends the whole item back (Homebox replaces it on PUT) with only the ticked fields
changed. Tags are only ever added, a new tag is made only when ticked, and a place only moves when
ticked. "Tick all sure" ticks only what fills an empty field or adds an existing tag."""

import asyncio
import json
from typing import Any, NamedTuple

from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError, HomeboxNotFound, HomeboxUnavailable
from whatsit.saving import snapshot
from whatsit.schemas import ApproveIn, TidyItem, User
from whatsit.tidy.schema import GONE
from whatsit.tidy.view import (
    KEYS,
    NOT_CHANGEABLE,
    NOT_FOR_CHAT,
    REACHED,
    STALE,
    _empty,
    _own_item,
    _parent,
    _tag_ids,
    _text,
    _touch,
    intended_of,
    item_view,
    own_tidy,
    unmatched,
)

NOTHING_TICKED = ApiError(422, "nothing_ticked", "Tick something to save first.")
PLACE_STAYED = "Everything else is back. Move it back in Homebox."
TAG_GONE = ApiError(409, "stale", "A tag was removed in Homebox. Reload and try again.")


class Ticked(NamedTuple):
    fields: tuple[str, ...] = ()  # result field names
    tags: tuple[str, ...] = ()  # ids of tags to add (existing, or made on approval)
    place: bool = False


_TAG_LOCKS: dict[str, asyncio.Lock] = {}


def _norm(name: str) -> str:
    return " ".join(name.split()).casefold()


def tidy_changes(current: dict, ticked: Ticked, result: dict) -> dict:
    """What to change in Homebox: only what is ticked. Tags are the item's own plus the ticked."""
    changes: dict[str, Any] = {KEYS[f]: result["fields"][f]["value"] for f in ticked.fields}
    if ticked.tags:
        have = _tag_ids(current)
        changes["tagIds"] = [*have, *[t for t in dict.fromkeys(ticked.tags) if t not in have]]
    if ticked.place:
        place = result["place"]["id"]
        changes["parentId"] = place
        if current.get("locationId") is not None:
            changes["locationId"] = place
    return changes


def sure_ticks(view: TidyItem) -> Ticked:
    """Decision 6: sure suggestions that fill an empty field nobody changed, and sure existing
    tags. Never a filled field, a new tag or a place."""
    fields = tuple(s.field for s in view.suggestions if s.sure and s.fills and not s.changed)
    tags = tuple(t.id for t in view.tags if t.sure and not t.new and t.id)
    return Ticked(fields, tags, False)


def _same(a: Any, b: Any) -> bool:
    return (a or "") == (b or "") if isinstance(a, str | None) else a == b


async def _release(db: Any, iid: str, *, maybe_done: bool = False) -> None:
    """A refused or failed save puts the item back so it can be looked at again. The revision moves
    on, never back: a client holding the number from during the save must reload. A chat tidy
    whose chat was deleted meanwhile is put aside instead, unless the save may have reached
    Homebox: that stays ready, so it can still be marked as saved."""
    await db.execute(
        "UPDATE tidy_items SET revision = revision + 1, state = CASE WHEN ? = 0 AND EXISTS ("
        "SELECT 1 FROM tidies t WHERE t.id = tidy_items.tidy_id AND t.origin = 'chat' "
        "AND t.chat_id IS NULL) THEN 'dismissed' ELSE 'ready' END "
        "WHERE id = ? AND state = 'saving'",
        (int(maybe_done), iid),
    )


async def _resolve_tags(
    db: Any, client: Any, cid: str, wanted: list[str], result: dict
) -> tuple[str, ...]:
    """Ids for the ticked tags (by name, from this result only). A new one is looked for by name
    first and made only if the collection still lacks it."""
    offered = {_norm(t["name"]): t for t in result.get("tags", [])}
    picks = []
    for name in dict.fromkeys(_norm(n) for n in wanted):
        if name not in offered:
            raise ApiError(422, "unknown_tag", "That tag wasn't suggested.")
        picks.append(offered[name])
    if not picks:
        return ()
    lock = _TAG_LOCKS.setdefault(cid, asyncio.Lock())
    async with lock:  # list, look by name, make: one at a time, or two items make a tag twice
        return await _tag_ids_for(db, client, cid, picks)


async def _tag_ids_for(db: Any, client: Any, cid: str, picks: list[dict]) -> tuple[str, ...]:
    known = await client.tags()
    by_name = {_norm(t.name): t.id for t in known}
    ids = {t.id for t in known}
    out: list[str] = []
    for pick in picks:
        if pick.get("id") and not pick.get("new"):
            if pick["id"] not in ids:
                raise TAG_GONE
            out.append(pick["id"])
        elif (found := by_name.get(_norm(pick["name"]))) is not None:
            out.append(found)  # cut off the list earlier, or made since: no second one
        else:
            made = await client.create_tag(pick["name"])
            await db.execute("DELETE FROM collection_tags WHERE collection_id = ?", (cid,))
            by_name[_norm(made.name)] = made.id
            out.append(made.id)
    return tuple(out)


async def approve(
    state: Any, user: User, tid: str, iid: str, body: ApproveIn, *, only_fills: bool = False
) -> TidyItem:
    """Write the ticked suggestions. `only_fills` (tick all sure) refuses to replace a filled
    field, make a tag or move the item, whatever was ticked."""
    db = state.db
    tidy, row = await _own_item(db, user, tid, iid)
    cid = tidy["collection_id"]
    await state.memberships.require(user, cid)
    if not (body.fields or body.tags or body.place):
        raise NOTHING_TICKED
    got = await db.fetchall(
        "UPDATE tidy_items SET state = 'saving', revision = revision + 1, request_id = ? "
        "WHERE id = ? AND revision = ? AND state = 'ready' RETURNING id",
        (body.request_id, iid, body.revision),
    )
    if not got:
        now = await db.fetchone("SELECT revision, state, request_id FROM tidy_items WHERE id = ?",
                                (iid,))  # fmt: skip
        if now["request_id"] == body.request_id and now["state"] in ("saving", "saved"):
            return await item_view(state, user, tid, iid, fresh=False)  # the same press again
        raise STALE if now["revision"] != body.revision else NOT_CHANGEABLE
    try:
        recovered = await _write(state, user, tidy, row, body, only_fills)
    except BaseException as exc:
        maybe = True if exc is REACHED else getattr(exc, "maybe_done", None)
        if maybe is None:  # a cancel or crash: if the PUT was already meant, it may have gone out
            fresh = await db.fetchone("SELECT before FROM tidy_items WHERE id = ?", (iid,))
            maybe = not isinstance(exc, ApiError) and intended_of(fresh) is not None
        await _release(db, iid, maybe_done=bool(maybe))
        raise
    await _touch(db, tid)
    shown = await item_view(state, user, tid, iid, fresh=False)
    return shown.model_copy(update={"recovered": True}) if recovered else shown


async def _write(state: Any, user: User, tidy: Any, row: Any, body: ApproveIn, only: bool) -> bool:
    """Send the ticked changes. True when the reply was lost and a read of Homebox showed the
    change had arrived (it is then recorded as saved). A lost reply never sends a second PUT."""
    db, cid, iid = state.db, tidy["collection_id"], row["id"]
    result = json.loads(row["result"] or "{}")
    seen = json.loads(row["seen"] or "{}")
    client = await state.memberships.client(user, cid)
    try:
        try:
            current = await client.item(row["item_id"])
        except HomeboxNotFound:
            await db.execute(
                "UPDATE tidy_items SET state = 'gone', problem = ? WHERE id = ?", (GONE, iid)
            )
            raise ApiError(409, "gone", GONE) from None
        meant = intended_of(row)
        if meant and not unmatched(current, meant):  # an earlier save may have landed: never again
            raise REACHED
        await db.execute(
            "UPDATE tidy_items SET before = NULL WHERE id = ? AND state = 'saving'", (iid,)
        )
        fields = tuple(f for f in dict.fromkeys(body.fields) if f in result.get("fields", {}))
        if len(fields) != len(set(body.fields)) or (body.place and not result.get("place")):
            raise ApiError(422, "unknown_suggestion", "That wasn't suggested.")
        for f in fields:
            now = _text(current.get(KEYS[f]))
            if not _same(now, _text(seen.get(KEYS[f]))):
                raise STALE  # changed since the AI looked: ticked, so refused
            if only and not _empty(now):
                raise STALE
        if body.place and _parent(current) != seen.get("parent"):
            raise STALE
        if only and (body.place or any(t.get("new") for t in _picked(result, body.tags))):
            raise STALE
        tags = await _resolve_tags(db, client, cid, body.tags, result)
        ticked = Ticked(fields, tags, body.place)
        changes = tidy_changes(current, ticked, result)
        before = {
            "fields": {k: current.get(k) for k in changes if k in KEYS.values()},
            "added": [t for t in changes.get("tagIds", []) if t not in _tag_ids(current)],
            "parent": _parent(current) if body.place else None,
            "moved": body.place,
        }
        applied = [
            *fields, *(["tags"] if before["added"] else []), *(["place"] if body.place else [])
        ]  # fmt: skip
        # Kept before sending: if the reply is lost, this is what to look for in Homebox.
        kept = {**before, "intended": {
            "fields": {k: v for k, v in changes.items() if k in KEYS.values()},
            "added": before["added"],
            "parent": changes.get("parentId") if body.place else None,
            "applied": applied,
        }}  # fmt: skip
        await db.execute(
            "UPDATE tidy_items SET before = ? WHERE id = ? AND request_id = ? AND state = 'saving'",
            (json.dumps(kept), iid, body.request_id),
        )
        recovered = False
        try:
            await client.update_item(row["item_id"], current, changes)
            after_item = None
        except HomeboxUnavailable as lost:
            if not lost.maybe_done:
                raise
            try:  # only a read: the PUT is never sent again
                after_item = await client.item(row["item_id"])
            except HomeboxError:
                raise lost from None
            if unmatched(after_item, kept["intended"]):
                raise lost from None
            recovered = True
        if after_item is None:
            try:
                after_item = await client.item(row["item_id"])
            except HomeboxError:
                after_item = None  # undo will then ask for "anyway"
        after = json.dumps(snapshot(after_item)) if after_item is not None else None
    except HomeboxError as exc:
        shared = await state.memberships.translate(user, cid, exc)
        failed = ApiError(shared.status, shared.code, shared.message, shared.extra)  # a copy:
        failed.maybe_done = bool(getattr(exc, "maybe_done", False))  # the shared one stays clean
        raise failed from None
    await db.execute(
        "UPDATE tidy_items SET state = 'saved', applied = ?, before = ?, after = ?, saved_at = ?, "
        "problem = NULL WHERE id = ?",
        (json.dumps(applied), json.dumps(before), after, utcnow(), iid),
    )
    return recovered


def _picked(result: dict, names: list[str]) -> list[dict]:
    want = {_norm(n) for n in names}
    return [t for t in result.get("tags", []) if _norm(t["name"]) in want]


async def approve_sure(state: Any, user: User, tid: str) -> dict:
    """Tick all sure on every ready item of a tidy. Each item is its own save; one that can't be
    saved (changed, nothing sure) is left for a person."""
    db = state.db
    tidy = await own_tidy(db, user, tid)
    if tidy["origin"] == "chat":
        raise NOT_FOR_CHAT
    rows = await db.fetchall(
        "SELECT id, revision FROM tidy_items WHERE tidy_id = ? AND state = 'ready' "
        "ORDER BY position",
        (tid,),
    )
    approved = left = 0
    for r in rows:
        view = await item_view(state, user, tid, r["id"], fresh=True)
        ticked = sure_ticks(view)
        if view.state != "ready" or view.reached or not (ticked.fields or ticked.tags):
            left += 1
            continue
        names = [t.name for t in view.tags if t.id in ticked.tags]
        body = ApproveIn(revision=r["revision"], request_id=f"sure-{r['id']}-{r['revision']}",
                         fields=list(ticked.fields), tags=names)  # fmt: skip
        try:
            await approve(state, user, tid, r["id"], body, only_fills=True)
            approved += 1
        except ApiError:
            left += 1
    return {"approved": approved, "left": left}


async def confirm(state: Any, user: User, tid: str, iid: str, revision: int) -> TidyItem:
    """A save whose reply was lost: if Homebox now holds what it meant to write, record it as saved
    so it can be undone. Only reads Homebox; never writes."""
    db = state.db
    tidy, row = await _own_item(db, user, tid, iid)
    cid = tidy["collection_id"]
    await state.memberships.require(user, cid)
    if row["revision"] != revision:
        raise STALE
    meant = intended_of(row)
    if row["state"] not in ("ready", "failed", "dismissed") or not meant:
        raise NOT_CHANGEABLE
    if row["state"] in ("failed", "dismissed") and await db.fetchone(
        "SELECT 1 FROM tidy_items WHERE user_id = ? AND collection_id = ? AND item_id = ? "
        "AND state = 'saved' AND rowid > (SELECT rowid FROM tidy_items WHERE id = ?)",
        (row["user_id"], row["collection_id"], row["item_id"], iid),
    ):  # confirming would bring back an older save that a newer one has replaced
        raise ApiError(
            409,
            "newer_save",
            "This item was tidied and saved again since, so this change can't be marked as saved.",
        )
    client = await state.memberships.client(user, cid)
    try:
        current = await client.item(row["item_id"])
    except HomeboxNotFound:
        raise ApiError(409, "gone", GONE) from None
    except HomeboxError as exc:
        raise await state.memberships.translate(user, cid, exc) from None
    if differs := unmatched(current, meant):
        raise ApiError(
            409,
            "item_changed",
            "Homebox doesn't hold this change: " + ", ".join(differs) + ".",
            {"changes": differs},
        )
    before = {k: v for k, v in json.loads(row["before"]).items() if k != "intended"}
    claimed = await db.fetchall(
        "UPDATE tidy_items SET state = 'saved', revision = revision + 1, applied = ?, before = ?, "
        "after = ?, saved_at = ?, problem = NULL "
        "WHERE id = ? AND revision = ? AND state IN ('ready', 'failed', 'dismissed') "
        "RETURNING id",
        (json.dumps(meant["applied"]), json.dumps(before), json.dumps(snapshot(current)),
         utcnow(), iid, revision),
    )  # fmt: skip
    if not claimed:
        raise STALE
    await _touch(db, tid)
    return await item_view(state, user, tid, iid, fresh=False)


def _differs(saved: dict, now: dict) -> list[str]:
    return [k for k in saved if saved.get(k) != now.get(k)]


async def undo(state: Any, user: User, tid: str, iid: str, revision: int, anyway: bool) -> TidyItem:
    """Put back what a save changed, unless somebody changed the item since. Tags a save made stay
    in Homebox; tags it added to the item are taken off."""
    db = state.db
    tidy, row = await _own_item(db, user, tid, iid)
    cid = tidy["collection_id"]
    await state.memberships.require(user, cid)
    if row["revision"] != revision:
        raise STALE
    if row["state"] != "saved" or not row["before"]:
        raise NOT_CHANGEABLE
    before = json.loads(row["before"])
    saved = json.loads(row["after"]) if row["after"] else None
    client = await state.memberships.client(user, cid)
    try:
        try:
            current = await client.item(row["item_id"])
        except HomeboxNotFound:
            await db.execute(
                "UPDATE tidy_items SET state = 'gone', problem = ?, revision = revision + 1 "
                "WHERE id = ? AND revision = ? AND state = 'saved'",
                (GONE, iid, revision),
            )
            return await item_view(state, user, tid, iid, fresh=False)
        seen = _differs(saved, snapshot(current)) if saved is not None else ["everything"]
        if seen and not anyway:  # before claiming: a refusal leaves the revision as it was
            raise ApiError(
                409,
                "item_changed",
                "Changed in Homebox since saving: " + ", ".join(seen) + ".",
                {"changes": seen},
            )
    except HomeboxError as exc:
        raise await state.memberships.translate(user, cid, exc) from None
    changes: dict[str, Any] = dict(before["fields"])
    if before["added"]:
        changes["tagIds"] = [t for t in _tag_ids(current) if t not in before["added"]]
    stayed = before["moved"] and not before["parent"]  # had no place: Homebox can't be told none
    if before["moved"] and not stayed:
        changes["parentId"] = before["parent"]
        if current.get("locationId") is not None:
            changes["locationId"] = before["parent"]
    claimed = await db.fetchall(
        "UPDATE tidy_items SET revision = revision + 1 "
        "WHERE id = ? AND revision = ? AND state = 'saved' RETURNING id",
        (iid, revision),
    )
    if not claimed:  # another press got there first
        raise STALE
    held = revision + 1
    try:
        if changes:  # a place-only move from no place has nothing to put back
            await client.update_item(row["item_id"], current, changes)
    except BaseException as exc:
        await db.execute(  # let it be tried again: the revision moves on, never back
            "UPDATE tidy_items SET revision = revision + 1 WHERE id = ? AND revision = ?",
            (iid, held),
        )
        if isinstance(exc, HomeboxError):
            raise await state.memberships.translate(user, cid, exc) from None
        raise
    done = await db.fetchall(
        "UPDATE tidy_items SET state = 'undone', undone_at = ?, problem = ?, "
        "revision = revision + 1 WHERE id = ? AND revision = ? AND state = 'saved' RETURNING id",
        (utcnow(), PLACE_STAYED if stayed else None, iid, held),
    )
    if not done:
        raise STALE
    await _touch(db, tid)
    return await item_view(state, user, tid, iid, fresh=False)
