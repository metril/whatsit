"""Is a draft already in Homebox, or already on the sheet? Reads only: it never writes to Homebox.

The Checker looks at drafts that have no check since their last edit. It asks Homebox for items
that share a serial, a model or a name, opens the candidates (a search row has no serial or
model), and writes what it found with the draft. A person decides what to do about a match.
"""

import asyncio
import difflib
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Literal

from whatsit.autosave import consider
from whatsit.errors import ApiError
from whatsit.homebox_client import (
    HomeboxError,
    HomeboxForbidden,
    HomeboxNotFound,
    HomeboxUnauthorized,
)
from whatsit.recognise.rules import clean_text
from whatsit.saving import item_name
from whatsit.users import get_user

log = logging.getLogger(__name__)

CLOSE = 0.85
MAX_MATCHES = 5
SEARCH_LIMIT = 10
RETRY_S = (30, 60, 120)
LATER_S = 300
IDLE_S = 30.0
MAX_TRIES = 5  # lost races in a row before the check is put off
WHY_ORDER = {"serial": 0, "model": 1, "name": 2}

type Why = Literal["serial", "model", "name"]

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def close_name(a: str, b: str) -> bool:
    """The same numbers in both, so M3x8 and M3x12 are different, and mostly the same letters."""
    a, b = " ".join(a.casefold().split()), " ".join(b.casefold().split())
    if not a or not b or set(_NUMBER.findall(a)) != set(_NUMBER.findall(b)):
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= CLOSE


def _same(a: Any, b: Any) -> bool:
    a, b = str(a or "").strip().casefold(), str(b or "").strip().casefold()
    return bool(a) and a == b


def why_same(draft: dict, other: dict) -> Why | None:
    """Both are `name, size, manufacturer, model_number, serial_number` (a draft's value)."""
    if _same(draft.get("serial_number"), other.get("serial_number")):
        return "serial"
    if _same(draft.get("model_number"), other.get("model_number")) and _same(
        draft.get("manufacturer"), other.get("manufacturer")
    ):
        return "model"
    mine = item_name(str(draft.get("name") or ""), str(draft.get("size") or ""))
    theirs = item_name(str(other.get("name") or ""), str(other.get("size") or ""))
    return "name" if close_name(mine, theirs) else None


def _homebox_value(item: dict) -> dict:
    return {
        "name": str(item.get("name") or ""),
        "size": "",  # Homebox keeps it in the name
        "manufacturer": item.get("manufacturer"),
        "model_number": item.get("modelNumber"),
        "serial_number": item.get("serialNumber"),
    }


class Checker:
    def __init__(self, state, *, clock: Callable[[], float] = time.time) -> None:
        self._state = state  # db, memberships; optionally settings
        self._db = state.db
        self._clock = clock
        self._wake = asyncio.Event()
        self._loop: asyncio.Task[None] | None = None
        self._tries: dict[str, int] = {}
        self._later: dict[str, float] = {}  # draft -> not before

    async def start(self) -> None:
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        task, self._loop = self._loop, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def wake(self) -> None:
        self._wake.set()

    async def drain(self) -> None:
        """For tests: check what is due once."""
        await self._pass()

    async def _forever(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._pass()
            except Exception:
                log.exception("The duplicate check could not look for drafts")
            wait = IDLE_S
            if self._later:
                wait = min(wait, max(0.05, min(self._later.values()) - self._clock()))
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except TimeoutError:
                pass

    async def _pass(self) -> None:
        # A draft that has a `create` step is in Homebox (or may be): it would find itself.
        rows = await self._db.fetchall(
            "SELECT id FROM drafts WHERE checked_rev IS NULL "
            "AND state IN ('ready', 'approved', 'save_failed') AND NOT EXISTS "
            "(SELECT 1 FROM save_steps s WHERE s.draft_id = drafts.id AND s.step = 'create') "
            "AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id = drafts.photo_id "
            "AND p.deleted_at IS NOT NULL) "
            "ORDER BY created_at, id"
        )
        now = self._clock()
        due = {r["id"] for r in rows}
        for did in set(self._later) - due:
            self._later.pop(did, None)
            self._tries.pop(did, None)
        for row in rows:
            did = row["id"]
            if self._later.get(did, 0) > now:
                continue
            try:
                done = await self.check(did)
            except Exception:
                log.exception("A duplicate check failed")
                done = False
            if done:
                self._later.pop(did, None)
                self._tries.pop(did, None)
            else:
                n = self._tries.get(did, 0)
                self._tries[did] = n + 1
                self._later[did] = self._clock() + (RETRY_S[n] if n < len(RETRY_S) else LATER_S)

    # -- one draft ----------------------------------------------------------------------------

    async def check(self, draft_id: str) -> bool:
        """False when Homebox could not be asked. The result is written only if nobody changed
        the draft meanwhile; else the new values are checked."""
        for _ in range(MAX_TRIES):
            row = await self._db.fetchone(
                "SELECT d.id, d.session_id, d.value, d.checks, d.revision, d.dismissed, "
                "d.homebox_id, s.collection_id, s.created_by, j.person_id "
                "FROM drafts d JOIN sessions s ON s.id = d.session_id "
                "LEFT JOIN jobs j ON j.id = d.job_id WHERE d.id = ?",
                (draft_id,),
            )
            if row is None:
                return True
            made = await self._look(row)
            if made is None:
                return False
            matches, by = made
            checks = [c for c in json.loads(row["checks"]) if c not in ("duplicate", "unchecked")]
            if matches:
                checks.append("duplicate")
            hit = await self._db.fetchone(
                "UPDATE drafts SET duplicates = ?, checked_rev = revision, checked_by = ?, "
                "checks = ? WHERE id = ? AND revision = ? RETURNING id",
                (json.dumps(matches), by, json.dumps(checks), draft_id, row["revision"]),
            )
            if hit is not None:
                await consider(self._state, draft_id)
                return True
        return False

    async def _look(self, row: Any) -> tuple[list[dict], int] | None:
        value = json.loads(row["value"])
        dismissed = set(json.loads(row["dismissed"]))
        found, by = None, 0
        # The key of whoever had the photos read, else the one who started the session.
        for person in dict.fromkeys(p for p in (row["person_id"], row["created_by"]) if p):
            try:
                found = await self._homebox(row, person, value)
            except (ApiError, HomeboxUnauthorized, HomeboxForbidden):
                continue  # no key that works, or no access: the next person's
            except HomeboxError:
                return None
            if found is not None:
                by = person
                break
        if found is None:
            return None
        link = None
        settings = getattr(self._state, "settings", None)
        if settings is not None and (url := settings.get().homebox_url):
            link = url.rstrip("/")
        matches = [
            {
                "kind": "homebox",
                "id": item_id,
                "name": clean_text(str(item.get("name") or ""), 255),
                "why": why,
                "url": f"{link}/item/{item_id}" if link else None,
            }
            for item_id, item in found.items()
            if item_id not in dismissed and (why := why_same(value, _homebox_value(item)))
        ]
        for other in await self._db.fetchall(
            "SELECT id, value FROM drafts WHERE session_id = ? AND id != ? "
            "AND state NOT IN ('skipped', 'saved', 'merged')",
            (row["session_id"], row["id"]),
        ):
            if other["id"] in dismissed:
                continue
            theirs = json.loads(other["value"])
            if why := why_same(value, theirs):
                name = item_name(str(theirs.get("name") or ""), str(theirs.get("size") or ""))
                matches.append(
                    {"kind": "draft", "id": other["id"], "name": name, "why": why, "url": None}
                )
        matches.sort(key=lambda m: WHY_ORDER[m["why"]])
        return matches[:MAX_MATCHES], by

    async def _homebox(self, row: Any, person: int, value: dict) -> dict[str, dict] | None:
        """Homebox items that may be the same: one search per serial, model and name, each
        candidate opened once. None when the person is gone."""
        user = await get_user(self._db, person)
        if user is None:
            return None
        client = await self._state.memberships.client(user, row["collection_id"])
        name = item_name(str(value.get("name") or ""), str(value.get("size") or ""))
        terms = [str(value.get(k) or "").strip() for k in ("serial_number", "model_number")]
        terms = [t for t in [*terms, name.strip()] if t]
        ids: dict[str, None] = {}
        for term in dict.fromkeys(terms):
            for item in await client.search_items(term, SEARCH_LIMIT):
                if isinstance(item.get("id"), str) and item["id"] != row["homebox_id"]:
                    ids.setdefault(item["id"])

        async def open_one(item_id: str) -> tuple[str, dict | None]:
            try:
                return item_id, await client.item(item_id)
            except HomeboxNotFound:
                return item_id, None  # deleted since the search

        opened = await asyncio.gather(*(open_one(i) for i in ids))
        return {i: item for i, item in opened if item is not None}
