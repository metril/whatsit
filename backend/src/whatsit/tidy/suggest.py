"""Suggest: one AI call per item, cleaned by code and stored for review.

Reads Homebox and writes only whatsit's own tables. Nothing here changes an item in Homebox: the
AI's words are checked against the schema, and a tag or place ref that was not offered is dropped.
Places and tags come from Homebox, never from the AI."""

import asyncio
import json
import logging
from typing import Any

from whatsit.ai.types import AiError
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.find.photo import NotAPhoto, ai_image
from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxError,
    HomeboxForbidden,
    HomeboxNotFound,
    HomeboxUnauthorized,
    HomeboxUnavailable,
)
from whatsit.recognise.rules import LIMITS, clean_text
from whatsit.recognise.tags import tags_for
from whatsit.saving import snapshot
from whatsit.schemas import Tag
from whatsit.spending import Paused
from whatsit.tidy.prompt import Flat, codes, flatten, tidy_prompt
from whatsit.tidy.schema import (
    FAILED,
    GONE,
    LOOKS_TIDY,
    LOST,
    MAX_ATTEMPTS,
    MAX_NEW_TAGS,
    MAX_TAG_CODES,
    NEW_TAG_LENGTH,
    REASON_CHARS,
    UNREAD,
    TidyResult,
)
from whatsit.users import get_user

log = logging.getLogger(__name__)

AT_ONCE = 2
PERIOD_S = 30.0
# What a try says to the round: carry on, this person can't be served now, or AI is waiting.
DONE, PERSON_WAITS, AI_WAITS = "done", "person", "ai"
# The AI could not be asked, or says "later": no attempt is counted.
WAITS = ("auth", "credit", "rate_limit", "connection", "unsupported")
# result field -> where Homebox keeps it
FIELDS = {"name": "name", "description": "description", "manufacturer": "manufacturer",
          "model_number": "modelNumber", "notes": "notes"}  # fmt: skip


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def clean(
    result: TidyResult,
    item: dict,
    tags: list[Tag] | None,
    places: list[Flat] | None,
    photo_sent: bool,
    also: str = "",
) -> dict:
    """What is left of the AI's answer: {"fields": {field: {value, reason, sure}}, "tags": [{id,
    name, new, sure}], "place": {id, reason} | None}. Text is cleaned and cut; a value the same as
    now, a maker or model that is nowhere in the item's text (unless the photo was sent), a tag
    the item has, and any code that was not offered are dropped. `also` is more text a maker or
    model may come from (the person's own words in a chat)."""
    fields: dict[str, dict] = {}
    text = " ".join(
        [clean_text(str(item.get(k) or ""), 1000) for k in ("name", "description", "notes")]
        + [clean_text(also, 1000)]
    ).casefold()
    for field, key in FIELDS.items():
        said = getattr(result, field)
        if said is None:
            continue
        value = clean_text(said.value, LIMITS[field])
        if not value or _same(value, str(item.get(key) or "")):
            continue
        if field in ("manufacturer", "model_number") and not photo_sent:
            if " ".join(value.split()).casefold() not in " ".join(text.split()):
                continue
        fields[field] = {
            "value": value,
            "reason": clean_text(said.reason, REASON_CHARS),
            "sure": said.sure,
        }
    picked, new = _tags(result, item, tags)
    place = None
    if places is not None and result.place is not None:
        flat = next((p for p in places if p.ref == result.place.strip()), None)
        here = {
            ref["id"]
            for key in ("location", "parent")
            if isinstance(ref := item.get(key), dict) and isinstance(ref.get("id"), str)
        }
        if flat is not None and flat.id not in here:
            place = {"id": flat.id, "reason": clean_text(result.place_reason, REASON_CHARS)}
    return {
        "fields": fields,
        "tags": [
            {"id": t.id, "name": t.name, "new": False, "sure": result.tags_sure} for t in picked
        ]
        + [{"id": None, "name": n, "new": True, "sure": result.tags_sure} for n in new],
        "place": place,
    }


def _tags(result: TidyResult, item: dict, tags: list[Tag] | None) -> tuple[list[Tag], list[str]]:
    """Existing tags the item lacks, then up to 2 new names. Without the list, none."""
    if tags is None:
        return [], []
    have = {
        t["id"]
        for t in (item.get("tags") if isinstance(item.get("tags"), list) else [])
        if isinstance(t, dict) and isinstance(t.get("id"), str)
    }
    known = codes(tags)
    by_name = {" ".join(t.name.split()).casefold(): t for t in tags}
    picked: list[Tag] = []

    def take(tag: Tag) -> None:
        if tag.id not in have and tag not in picked:
            picked.append(tag)

    for code in result.tags[:MAX_TAG_CODES]:
        if (tag := known.get(code.strip())) is not None:
            take(tag)
    new: list[str] = []
    for raw in result.new_tags:
        name = clean_text(raw, NEW_TAG_LENGTH + 1)
        if not name or len(name) > NEW_TAG_LENGTH:
            continue
        if (tag := by_name.get(name.casefold())) is not None:
            take(tag)  # it exists: a tag, not a new one
        elif name.casefold() not in {n.casefold() for n in new} and len(new) < MAX_NEW_TAGS:
            new.append(name)
    return picked[:MAX_TAG_CODES], new


UNSURE_SAVE = "May have been saved. Check Homebox."


class Tidier:
    """Works the queue of `tidy_items`: two at a time, oldest first. Pausing AI pauses only this:
    the items stay queued and the next round tries again."""

    def __init__(self, state: Any, *, period_s: float = PERIOD_S) -> None:
        self._state = state
        self._db = state.db
        self._period = period_s
        self._wake_event = asyncio.Event()
        self._loop: asyncio.Task[None] | None = None

    # -- lifecycle ----------------------------------------------------------------------------

    async def start(self) -> None:
        await self._db.execute("UPDATE tidy_items SET state = 'queued' WHERE state = 'suggesting'")
        await self._db.execute(  # a save the restart cut short: a person looks in Homebox
            "UPDATE tidy_items SET state = 'failed', problem = ?, revision = revision + 1 "
            "WHERE state = 'saving'",
            (UNSURE_SAVE,),
        )
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        task, self._loop = self._loop, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def wake(self) -> None:
        self._wake_event.set()

    async def drain(self) -> None:
        """For tests: work the queue until nothing more can be done now."""
        await self._round()

    async def _forever(self) -> None:
        while True:
            self._wake_event.clear()
            try:
                await self._round()
            except Exception:
                log.exception("Tidy could not run")
            try:
                await asyncio.wait_for(self._wake_event.wait(), self._period)
            except TimeoutError:
                pass

    async def _round(self) -> None:
        waiting: set[int] = set()  # people who could not be served in this round
        while self._state.jobs.find_gate() is None:
            marks = ",".join("?" * len(waiting))
            rows = await self._db.fetchall(
                "SELECT i.id, i.user_id FROM tidy_items i JOIN tidies t ON t.id = i.tidy_id "
                f"WHERE i.state = 'queued' {f'AND i.user_id NOT IN ({marks})' if waiting else ''} "
                "ORDER BY t.created_at, i.position LIMIT ?",
                (*waiting, AT_ONCE),
            )
            if not rows:
                return
            outcomes = await asyncio.gather(
                *(self._try(r["id"]) for r in rows), return_exceptions=True
            )
            stop = False
            for row, outcome in zip(rows, outcomes, strict=True):
                if isinstance(outcome, BaseException):
                    if not isinstance(outcome, Exception):
                        raise outcome
                    log.error("One item could not be tidied", exc_info=outcome)
                    waiting.add(row["user_id"])
                elif outcome == PERSON_WAITS:
                    waiting.add(row["user_id"])
                elif outcome == AI_WAITS:
                    stop = True
            if stop:
                return

    async def _try(self, tidy_item_id: str) -> str:
        try:
            return await self.suggest(tidy_item_id)
        except Exception:  # a bug, perhaps after a paid call: it counts, so it can't go on for ever
            await self._release(tidy_item_id, attempt=True)
            raise
        except BaseException:  # cancelled: the item is tried again later
            await self._release(tidy_item_id)
            raise

    # -- one item -----------------------------------------------------------------------------

    async def suggest(self, tidy_item_id: str) -> str:
        """queued -> suggesting -> ready | none | failed | gone, or back to queued when it must
        wait. Returns what the round should do next."""
        state, db = self._state, self._db
        if state.jobs.find_gate() is not None:
            return AI_WAITS
        claimed = await db.fetchall(
            "UPDATE tidy_items SET state = 'suggesting' WHERE id = ? AND state = 'queued' "
            "RETURNING user_id, collection_id, item_id, tidy_id",
            (tidy_item_id,),
        )
        if not claimed:
            return DONE
        c = claimed[0]
        wants = await db.fetchone("SELECT photos, places FROM tidies WHERE id = ?", (c["tidy_id"],))
        user = await get_user(db, c["user_id"])
        if wants is None or user is None:
            await self._release(tidy_item_id, now=True, problem=LOST)
            return PERSON_WAITS
        try:
            client = await self._client(user, c["collection_id"])
            item = await client.item(c["item_id"])
            seen = snapshot(item)
            photo = await client.main_photo(item) if wants["photos"] else None
            tags = await tags_for(state, user, c["collection_id"], for_ai=True)
            places = flatten(await client.places()) if wants["places"] else None
        except HomeboxNotFound:
            await self._finish(tidy_item_id, "gone", problem=GONE)
            return DONE
        except (HomeboxError, ApiError) as exc:
            log.info("An item could not be read for tidying: %s", type(exc).__name__)
            lost = isinstance(exc, HomeboxForbidden) or (
                isinstance(exc, ApiError) and exc.status == 404
            )
            # Not this person's doing and bound to pass: an expired key (until they reconnect), a
            # short outage, or Homebox out of reach. These wait and count no try.
            waits = (
                isinstance(exc, HomeboxUnauthorized)
                or (isinstance(exc, ApiError) and exc.status in (409, 503))
                or (isinstance(exc, HomeboxUnavailable) and exc.status in (None, 502, 503, 504))
            )
            if lost:  # no longer this person's collection: never going to work
                await self._release(tidy_item_id, now=True, problem=LOST)
            elif waits:
                await self._release(tidy_item_id)
            else:  # answered, but not usably: three tries, like documents
                await self._release(tidy_item_id, attempt=True, problem=UNREAD)
            return PERSON_WAITS
        try:
            provider = state.ai.provider()
            image = (
                await state.photos.thread(ai_image, photo, provider) if photo is not None else None
            )
        except NotAPhoto:
            image = None
        except Paused:
            await self._release(tidy_item_id)
            return AI_WAITS
        fp = state.jobs.fingerprint()
        try:
            got = await state.ai.generate(
                "tidy", [image] if image is not None else [],
                tidy_prompt(
                    item, tags, places, state.ai.instructions("tidy"), state.ai.field_rules()
                ),
                TidyResult, person_id=user.id, group_id=None, provider=provider,
            )  # fmt: skip
        except Paused as stop:
            state.jobs.paused_outside(stop.reason, fp)
            await self._release(tidy_item_id)
            return AI_WAITS
        except AiError as exc:
            if exc.kind in WAITS:
                await self._release(tidy_item_id)
                return AI_WAITS
            await self._release(tidy_item_id, attempt=True, now=exc.kind == "invalid_response")
            return DONE
        state.jobs.answered(fp)
        left = clean(got.value, item, tags, places, image is not None)
        if not (left["fields"] or left["tags"] or left["place"]):
            await self._finish(tidy_item_id, "none", seen=seen, problem=LOOKS_TIDY)
        else:
            await self._finish(tidy_item_id, "ready", seen=seen, result=left)
        return DONE

    async def _client(self, user: Any, collection_id: str) -> HomeboxClient:
        await self._state.memberships.require(user, collection_id)
        return await self._state.memberships.client(user, collection_id)

    async def _finish(
        self,
        tidy_item_id: str,
        state: str,
        *,
        seen: dict | None = None,
        result: dict | None = None,
        problem: str | None = None,
    ) -> None:
        await self._db.execute(
            "UPDATE tidy_items SET state = ?, seen = ?, result = ?, problem = ? "
            "WHERE id = ? AND state = 'suggesting'",
            (
                state,
                None if seen is None else json.dumps(seen),
                None if result is None else json.dumps(result),
                problem,
                tidy_item_id,
            ),
        )
        await self._touch(tidy_item_id)

    async def _release(
        self, tidy_item_id: str, *, attempt: bool = False, now: bool = False, problem: str = FAILED
    ) -> None:
        """Back to queued. `attempt` counts one try and the third fails it; `now` fails at once."""
        await self._db.execute(
            "UPDATE tidy_items SET attempts = attempts + ?, "
            "state = CASE WHEN ? OR attempts + ? >= ? THEN 'failed' ELSE 'queued' END, "
            "problem = CASE WHEN ? OR attempts + ? >= ? THEN ? ELSE problem END "
            "WHERE id = ? AND state = 'suggesting'",
            (int(attempt), int(now), int(attempt), MAX_ATTEMPTS,
             int(now), int(attempt), MAX_ATTEMPTS, problem, tidy_item_id),
        )  # fmt: skip
        if attempt or now:  # a plain wait changes nothing, so it must not renew the retention
            await self._touch(tidy_item_id)

    async def _touch(self, tidy_item_id: str) -> None:
        await self._db.execute(
            "UPDATE tidies SET touched_at = ? "
            "WHERE id = (SELECT tidy_id FROM tidy_items WHERE id = ?)",
            (utcnow(), tidy_item_id),
        )
