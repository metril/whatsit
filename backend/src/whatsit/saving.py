"""Saving approved drafts to Homebox, one recorded step at a time, so that no retry, outage or
restart ever makes a second item.

The only place that writes items. A draft is worked on only after `save_session` claimed it from
`approved` (or `save_failed`, which keeps its approver) to `saving`. Every step is a `save_steps`
row; a retry starts at the first one that is not `done`. The draft, its place and the approver's
key are read again before every step and never kept past it.

Imports nothing from `ai`, `jobs`, `spending`, `recognise` or `drafts`: saving never reads AI
state.
"""

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple

from whatsit.crops import TooSmall, crop_of, cut, shrink
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxForbidden,
    HomeboxNotFound,
    HomeboxRejected,
    HomeboxUnauthorized,
    HomeboxUnavailable,
    NewItem,
    UploadTooLarge,
    asset_of,
    attachment_names,
)
from whatsit.label_request import label_on_save
from whatsit.schemas import User
from whatsit.sessions import is_sure, order_photos

log = logging.getLogger(__name__)

AT_ONCE = 3
ADOPT_AFTER_S = 30  # a create with no recorded answer is looked for in Homebox only after this
NEWEST = 100
MARKER = "whatsit:{}"  # followed by 16 hex digits when made
MAX_PHOTOS = 10
MAX_SHRINKS = 3
NAME_MAX = 255
DESCRIPTION_MAX = 1000
RETRY_S = (5, 10, 20, 40, 60)
LATER_S = 300
GIVE_UP_S = 3600
PHOTO_WAIT_S = 600  # a photo still being prepared is waited for this long, then left out
PHOTO_POLL_S = 10
BUG_RETRY_S = (10, 60)
IDLE_S = 30.0  # the longest the loop sleeps without being woken

TROUBLE = "Can't reach Homebox. Trying again by itself."
GAVE_UP = "Homebox didn't answer for an hour. Try again."
NO_ACCESS = "{name} can no longer reach this collection. Approve it again."
PLACE_GONE = "The place {path} isn't in Homebox any more. Move the photo to another place."
NO_PLACE = "Choose a place for this item first."
REFUSED = "Homebox didn't accept this item."
PHOTO_GONE = "Its photo was removed."
ITEM_GONE = "This item isn't in Homebox any more. Try again to save it as new."
TOO_BIG = "This photo is too big for Homebox's upload limit."
BUG = "Something went wrong saving this. Try again."
RECONNECT = "Waiting for {name} to reconnect Homebox."
PHOTO_NOT_KEPT = "Homebox didn't keep {n} photo(s). Try again."
PHOTO_RECHECK_S = 5  # before a photo Homebox answered but did not list is sent again
PHOTO_RECHECKS = 2  # sends again before the draft fails
STILL_PREPARING = "{n} photo was still being prepared and wasn't sent."
STILL_PREPARING_MANY = "{n} photos were still being prepared and weren't sent."
TARGET_GONE = "That item isn't in Homebox any more. Choose again or save as new."
BULK = "sure"  # `approved_how` of a draft approved with "approve every sure draft"
CHECK_HOMEBOX = (
    "Check Homebox for {name}: it may already be there. Reopen it and approve again to look for it."
)
AUTO = "auto"  # `approved_how` of a draft that auto-save approved
NOT_SURE = "This is no longer sure. Look at it again."
QUANTITY_MOVED = "Its quantity was changed in Homebox, so none was added. Check it there."
TARGET_UNSURE = "Homebox couldn't find the item just now. Saving will try again."
NO_SERVER = "Waiting for an administrator to set the Homebox address."


class _Gone(Exception):
    """The draft is not `saving` any more: stop without touching it."""


class _Later(Exception):
    """Not a failure: nothing more can be done before `until` (a clock reading)."""

    def __init__(self, until: float) -> None:
        super().__init__()
        self.until = until


class _Failed(Exception):
    def __init__(self, message: str, *, forget: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.forget = forget  # the item is not where the steps say: start over


class _Blocked(Exception):
    """Waits for `wake`: no key that works."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Shot(NamedTuple):
    id: str
    uploaded_by: int
    seq: int
    taken_at: str


class Ref(NamedTuple):
    id: str
    session_id: str


@dataclass(frozen=True)
class Job:
    id: str
    session_id: str
    group_id: str
    collection_id: str
    place_id: str | None
    place_path: list[str]
    photo_id: str | None
    value: dict[str, Any]
    box: tuple[float, float, float, float] | None
    crop: tuple[float, float, float, float] | None
    approved_by: int
    approver: str
    target_id: str | None = None
    add_quantity: bool = False
    approved_how: str | None = None


_SNAPSHOT = ("name", "description", "quantity", "manufacturer", "modelNumber", "serialNumber",
             "notes", "locationId", "archived")  # fmt: skip


def _ids(rows: Any) -> list[str]:
    found = [r.get("id") for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    return sorted(str(i) for i in found if i)


def snapshot(item: dict) -> dict:
    """What an item looks like when whatsit has finished with it, to tell later if anybody changed
    it. Tags and attachments are their ids, sorted; custom fields are name, type and value."""
    parent = item.get("parent")
    custom = item.get("fields")
    kept = {k: item.get(k) for k in _SNAPSHOT}
    kept["parent"] = parent.get("id") if isinstance(parent, dict) else None
    kept["tags"] = _ids(item.get("tags"))
    kept["attachments"] = _ids(item.get("attachments"))
    kept["fields"] = sorted(
        (
            [str(f.get("name")), str(f.get("type")), f.get(f"{f.get('type')}Value")]
            for f in (custom if isinstance(custom, list) else [])
            if isinstance(f, dict)
        ),
        key=str,
    )
    return kept


def item_name(name: str, size: str) -> str:
    """ "Name, size", the name cut so the whole fits what Homebox allows."""
    if not size:
        return name[:NAME_MAX]
    tail = f", {size}"[:NAME_MAX]
    return name[: NAME_MAX - len(tail)] + tail


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _moment(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


MAX_NEW_FIELDS = 10  # custom fields added to one item in one save
MAX_FIELD_VALUE = 255  # Homebox text fields hold this much


# A draft with no photo of its own still needs its item to have one: a deleted shoot saves nothing.
LIVE = (
    "AND (drafts.photo_id IS NOT NULL OR EXISTS (SELECT 1 FROM photos q "
    "WHERE q.group_id = drafts.group_id AND q.deleted_at IS NULL))"
)


class Saver:
    def __init__(self, state, *, clock: Callable[[], float] = time.time) -> None:
        self._state = state  # db, memberships, photos
        self._db = state.db
        self._clock = clock
        self._wake = asyncio.Event()
        self._loop: asyncio.Task[None] | None = None
        self._running: dict[str, asyncio.Task[None]] = {}
        self._later: dict[str, float] = {}  # draft -> not before
        self._blocked: set[str] = set()  # drafts waiting for a key or an address

    # -- lifecycle ----------------------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        """Whatever is in flight is cancelled; every step is safe to run again."""
        tasks = [t for t in (self._loop, *self._running.values()) if t is not None]
        self._loop = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def wake(self) -> None:
        """A key or the Homebox address changed: whatever waited for one tries again."""
        self._blocked.clear()
        self._later.clear()
        self._wake.set()

    async def save_session(self, session_id: str) -> int:
        """Claim every approved and every failed draft of the session. A claimed draft is
        `saving`; its photo must still be there. Returns how many were claimed."""
        await self._db.execute(  # counts of an earlier run of trouble must not carry over
            "DELETE FROM save_steps WHERE step IN ('trouble', 'bug', 'wait', 'photo-check') "
            "AND draft_id IN "
            "(SELECT id FROM drafts WHERE session_id = ? AND state IN ('approved', 'save_failed'))",
            (session_id,),
        )
        rows = await self._db.fetchall(
            "UPDATE drafts SET state = 'saving', problem = NULL, revision = revision + 1, "
            "touched_at = ? WHERE session_id = ? AND state IN ('approved', 'save_failed') "
            "AND approved_by IS NOT NULL AND NOT EXISTS (SELECT 1 FROM photos p "
            "WHERE p.id = drafts.photo_id AND p.deleted_at IS NOT NULL) " + LIVE + " RETURNING id",
            (utcnow(), session_id),
        )
        if rows:
            self._wake.set()
        return len(rows)

    async def claim(self, draft_id: str) -> bool:
        """Claim one draft that auto-save approved, and nothing else. Returns whether it was."""
        row = await self._db.fetchone(
            "UPDATE drafts SET state = 'saving', problem = NULL, revision = revision + 1, "
            "touched_at = ? WHERE id = ? AND state = 'approved' AND approved_how = ? "
            "AND approved_by IS NOT NULL AND NOT EXISTS (SELECT 1 FROM photos p "
            "WHERE p.id = drafts.photo_id AND p.deleted_at IS NOT NULL) " + LIVE + " RETURNING id",
            (utcnow(), draft_id, AUTO),
        )
        if row is not None:
            self._wake.set()
        return row is not None

    async def drain(self) -> None:
        """For tests: work until nothing can be done before the clock moves."""
        while True:
            await self._launch()
            tasks = list(self._running.values())
            if not tasks:
                return
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, BaseException) and not isinstance(result, Exception):
                    raise result  # the process was told to die: nothing more is done

    # -- the loop -----------------------------------------------------------------------------

    async def _forever(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._launch()
            except Exception:
                log.exception("Saving could not look for drafts")
            wait = IDLE_S
            if self._later:
                wait = min(wait, max(0.05, min(self._later.values()) - self._clock()))
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except TimeoutError:
                pass

    async def _launch(self) -> None:
        if len(self._running) >= AT_ONCE:
            return
        now = self._clock()
        rows = await self._db.fetchall(
            "SELECT id FROM drafts WHERE state = 'saving' ORDER BY approved_at, id"
        )
        saving = {r["id"] for r in rows}
        for did in set(self._later) | self._blocked:  # left `saving` some other way
            if did not in saving and did not in self._running:
                self._forget(did)
        for row in rows:
            did = row["id"]
            if len(self._running) >= AT_ONCE:
                break
            if did in self._running or did in self._blocked or self._later.get(did, 0) > now:
                continue
            task = asyncio.create_task(self._run(did))
            self._running[did] = task
            task.add_done_callback(lambda _, did=did: self._ended(did))

    def _ended(self, did: str) -> None:
        self._running.pop(did, None)
        self._wake.set()

    # -- one draft ----------------------------------------------------------------------------

    async def _run(self, did: str) -> None:
        try:
            await self._work(did)
        except _Gone:
            self._forget(did)
        except _Later as later:
            self._later[did] = later.until
        except _Failed as failed:
            await self._fail(did, failed.message, forget=failed.forget)
        except _Blocked as blocked:
            self._blocked.add(did)
            await self._say(did, blocked.message)
        except ApiError as exc:  # Memberships.client turning down a key that is not usable
            await self._no_key(did, exc)
        except HomeboxUnauthorized:
            await self._no_key(did, None)
        except HomeboxForbidden:  # whoever approved must approve again
            await self._fail(did, NO_ACCESS.format(name=await self._approver(did)), unapprove=True)
        except HomeboxNotFound:
            await self._not_found(did)
        except HomeboxRejected:
            await self._fail(did, REFUSED)
        except HomeboxUnavailable:
            await self._unavailable(did)
        except Exception:
            log.exception("Saving a draft failed")
            await self._bug(did)

    async def _no_key(self, did: str, exc: ApiError | None) -> None:
        self._blocked.add(did)
        text = NO_SERVER if exc is not None and exc.code == "server_not_configured" else RECONNECT
        await self._say(did, text.format(name=await self._approver(did)))

    async def _not_found(self, did: str) -> None:
        """A 404 after the item was made is also what a deleted place answers. Steps are thrown
        away only when the item itself is confirmed gone; else a retry would make a second one."""
        aimed = await self._db.fetchone("SELECT target_id FROM drafts WHERE id = ?", (did,))
        target = aimed["target_id"] if aimed is not None else None
        if target is not None:  # no place, no create: the item. Only a gone item forgets steps
            try:
                job = await self._load(did)
            except _Gone:
                self._forget(did)
                return
            except _Failed as failed:
                await self._fail(did, failed.message, forget=failed.forget)
                return
            try:
                await (await self._client(job)).item(target)
            except HomeboxNotFound:
                await self._fail(did, TARGET_GONE, forget=True)
                return
            except (ApiError, HomeboxUnauthorized) as exc:
                await self._no_key(did, exc if isinstance(exc, ApiError) else None)
                return
            except Exception:  # not confirmed gone: the steps done stay
                pass
            await self._fail(did, TARGET_UNSURE)
            return
        row = await self._db.fetchone(
            "SELECT homebox_id FROM save_steps WHERE draft_id = ? AND step = 'create' "
            "AND outcome = 'done'",
            (did,),
        )
        if row is None:
            await self._fail(did, ITEM_GONE)
            return
        try:  # this runs inside `_run`'s handler: what it raises must be dealt with here
            job = await self._load(did)
        except _Gone:
            self._forget(did)
            return
        except _Failed as failed:
            await self._fail(did, failed.message, forget=failed.forget)
            return
        try:
            await (await self._client(job)).item(row["homebox_id"])
        except HomeboxNotFound:
            await self._fail(did, ITEM_GONE, forget=True)
            return
        except (ApiError, HomeboxUnauthorized) as exc:  # no key that works: not a gone place
            await self._no_key(did, exc if isinstance(exc, ApiError) else None)
            return
        except Exception:  # not confirmed gone: keep the steps, or a retry makes a second item
            pass
        await self._fail(did, PLACE_GONE.format(path=" / ".join(job.place_path)))

    def _forget(self, did: str) -> None:
        self._later.pop(did, None)
        self._blocked.discard(did)

    async def _count(self, did: str, step: str) -> tuple[float, int]:
        """(first time, tries so far) of a run of trouble, kept in `save_steps` so a restart
        does not start it over; this try is counted."""
        now = self._clock()
        row = await self._db.fetchone(
            "INSERT INTO save_steps (draft_id, step, outcome, started_at, attempts) "
            "VALUES (?, ?, 'started', ?, 1) ON CONFLICT (draft_id, step) DO UPDATE SET "
            "attempts = attempts + 1 RETURNING started_at, attempts",
            (did, step, _stamp(now)),
        )
        return _moment(row["started_at"]), row["attempts"] - 1

    async def _unavailable(self, did: str) -> None:
        since, count = await self._count(did, "trouble")
        now = self._clock()
        if now - since >= GIVE_UP_S:
            await self._fail(did, GAVE_UP)
            return
        self._later[did] = now + (RETRY_S[count] if count < len(RETRY_S) else LATER_S)
        await self._say(did, TROUBLE)

    async def _bug(self, did: str) -> None:
        _, count = await self._count(did, "bug")
        if count >= len(BUG_RETRY_S):
            await self._fail(did, BUG)
            return
        self._later[did] = self._clock() + BUG_RETRY_S[count]

    async def _say(self, did: str, message: str) -> None:
        await self._db.execute(
            "UPDATE drafts SET problem = ? WHERE id = ? AND state = 'saving'", (message, did)
        )

    async def _fail(
        self, did: str, message: str, *, forget: bool = False, unapprove: bool = False
    ) -> None:
        gone = ", approved_by = NULL, approved_at = NULL, approved_how = NULL" if unapprove else ""
        statements: list[tuple[str, tuple[Any, ...]]] = [
            (
                "UPDATE drafts SET state = 'save_failed', problem = ?, revision = revision + 1, "
                f"touched_at = ?{gone} WHERE id = ? AND state = 'saving'",
                (message, utcnow(), did),
            ),
            ("DELETE FROM save_steps WHERE draft_id = ? AND step IN ('trouble', 'bug')", (did,)),
        ]
        if forget:  # only for a draft this just failed
            statements.append(
                (
                    "DELETE FROM save_steps WHERE draft_id = ? "
                    "AND (SELECT state FROM drafts WHERE id = ?) = 'save_failed'",
                    (did, did),
                )
            )
        await self._db.execute_atomic(statements)
        self._forget(did)

    async def _approver(self, did: str) -> str:
        row = await self._db.fetchone(
            "SELECT u.name FROM drafts d JOIN users u ON u.id = d.approved_by WHERE d.id = ?",
            (did,),
        )
        return row["name"] if row else ""

    # -- the steps ----------------------------------------------------------------------------

    async def _load(self, did: str) -> Job:
        """The draft as it is now. Anything but `saving`, or no approver, ends the work."""
        row = await self._db.fetchone(
            "SELECT d.*, g.place_id, g.place_path, s.collection_id, u.name AS approver "
            "FROM drafts d JOIN photo_groups g ON g.id = d.group_id "
            "JOIN sessions s ON s.id = d.session_id LEFT JOIN users u ON u.id = d.approved_by "
            "WHERE d.id = ? AND d.state = 'saving' AND d.approved_by IS NOT NULL",
            (did,),
        )
        if row is None:
            raise _Gone
        if row["photo_id"] is not None:
            photo = await self._db.fetchone(
                "SELECT deleted_at, purged_at FROM photos WHERE id = ?", (row["photo_id"],)
            )
            if photo is None or photo["deleted_at"] is not None:
                raise _Failed(PHOTO_GONE)
        elif not await self._db.fetchone(
            "SELECT 1 FROM photos WHERE group_id = ? AND deleted_at IS NULL", (row["group_id"],)
        ):
            raise _Failed(PHOTO_GONE)
        return Job(
            id=row["id"],
            session_id=row["session_id"],
            group_id=row["group_id"],
            collection_id=row["collection_id"],
            place_id=row["place_id"],
            place_path=json.loads(row["place_path"]),
            photo_id=row["photo_id"],
            value=json.loads(row["value"]),
            box=None if row["box"] is None else tuple(json.loads(row["box"])),
            crop=None if row["crop"] is None else tuple(json.loads(row["crop"])),
            approved_by=row["approved_by"],
            approver=row["approver"] or "",
            target_id=row["target_id"],
            add_quantity=bool(row["add_quantity"]),
            approved_how=row["approved_how"],
        )

    async def _client(self, job: Job) -> HomeboxClient:
        user = User(id=job.approved_by, name=job.approver, email=None, is_admin=False)
        return await self._state.memberships.client(user, job.collection_id)

    async def _steps(self, did: str) -> dict[str, Any]:
        rows = await self._db.fetchall("SELECT * FROM save_steps WHERE draft_id = ?", (did,))
        return {r["step"]: r for r in rows}

    async def _done(self, did: str, step: str, outcome: str = "done") -> None:
        """The step is finished: recorded, and any trouble before it is behind us."""
        await self._db.execute(
            "INSERT INTO save_steps (draft_id, step, outcome, finished_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (draft_id, step) DO UPDATE SET "
            "outcome = excluded.outcome, finished_at = excluded.finished_at",
            (did, step, outcome, utcnow()),
        )
        await self._progress(did)

    async def _progress(self, did: str) -> None:
        await self._db.execute(
            "DELETE FROM save_steps WHERE draft_id = ? AND step IN ('trouble', 'bug')", (did,)
        )
        await self._db.execute(
            "UPDATE drafts SET problem = NULL WHERE id = ? AND state = 'saving' "
            "AND problem IS NOT NULL",
            (did,),
        )

    async def _work(self, did: str) -> None:
        steps = await self._steps(did)
        job = await self._load(did)
        if job.target_id is not None:
            await self._work_target(did, job, job.target_id)
            return
        made = steps.get("create")
        if made is None and job.approved_how in (BULK, AUTO):
            if job.approved_how == AUTO:
                await self._still_switched_on(did, job)  # raises _Gone when it is not
            await self._still_sure(did)  # raises _Gone when it is not
        if made is None or made["outcome"] != "done":
            await self._new_tags(did, job)
            item_id = await self._create(did, made)
            await self._progress(did)
        else:
            item_id = made["homebox_id"]
        await self._placed(did, item_id)
        job = await self._load(did)
        plan, waiting = await self._photo_steps(job)
        if waiting:
            await self._wait_for_photos(did)  # raises _Later until they are ready or time is up
        for step, photo_id, kind in plan:
            if step not in (await self._steps(did)):
                sent = await self._photo(did, item_id, photo_id, kind, step == plan[0][0])
                await self._done(did, step, "done" if sent else "skipped")
        await self._placed(did, item_id)  # the group may have moved meanwhile
        await self._finish(did, item_id, waiting)

    async def _work_target(self, did: str, job: Job, item_id: str) -> None:
        """Photos (and, if asked, the quantity) for an item that is already in Homebox."""
        steps = await self._steps(did)
        if "target" not in steps:
            await (await self._client(job)).item(item_id)  # a 404 is `_not_found`'s
            await self._done(did, "target")
        if job.add_quantity:
            await self._add_quantity(did, job, item_id)
        job = await self._load(did)
        plan, waiting = await self._photo_steps(job)
        if waiting:
            await self._wait_for_photos(did)
        for step, photo_id, kind in plan:
            if step not in (await self._steps(did)):
                sent = await self._photo(did, item_id, photo_id, kind, False)
                await self._done(did, step, "done" if sent else "skipped")
        await self._finish(did, item_id, waiting)

    async def _add_quantity(self, did: str, job: Job, item_id: str) -> None:
        """Adds the draft's quantity once. "old->new" is recorded before the write; a retry reads
        the item and writes only if it still has `old`."""
        row = (await self._steps(did)).get("quantity")
        if row is not None and row["outcome"] == "done":
            return
        client = await self._client(job)
        current = await client.item(item_id)
        have = current.get("quantity")
        if row is None:
            if not isinstance(have, int):
                await self._moved(did)
                return
            marker = f"{have}->{have + int(job.value.get('quantity', 1))}"
            await self._db.execute(
                "INSERT INTO save_steps (draft_id, step, marker, outcome, started_at) "
                "VALUES (?, 'quantity', ?, 'started', ?) ON CONFLICT DO NOTHING",
                (did, marker, _stamp(self._clock())),
            )
            row = (await self._steps(did))["quantity"]
        old, new = (int(n) for n in row["marker"].split("->"))
        if have == new:
            await self._done(did, "quantity")
            return
        if have != old:
            await self._moved(did)
            return
        await client.update_item(item_id, current, {"quantity": new})
        await self._done(did, "quantity")

    async def _moved(self, did: str) -> None:
        """The quantity is not what it was: nothing is written, the photos go on, and the draft
        says so when it is saved."""
        await self._db.execute(
            "INSERT INTO save_steps (draft_id, step, outcome, finished_at) "
            "VALUES (?, 'quantity-moved', 'done', ?) ON CONFLICT DO NOTHING",
            (did, utcnow()),
        )
        await self._done(did, "quantity")

    async def _still_switched_on(self, did: str, job: Job) -> None:
        """Auto-save approved this draft: the switch must still be on, by the same person, and
        the draft read since it went on."""
        if not await self._gate_open(did):
            await self._release(did)

    async def _gate_open(self, did: str) -> bool:
        row = await self._db.fetchone(
            "SELECT 1 FROM drafts d JOIN sessions s ON s.id = d.session_id WHERE d.id = ? "
            "AND s.auto_save_by = d.approved_by AND d.created_at >= s.auto_save_at",
            (did,),
        )
        return row is not None

    async def _release(self, did: str, *, unsent: bool = False) -> None:
        """Back to `ready`, approval cleared. `unsent`: a `create` step that was never sent goes."""
        statements = [
            (
                "UPDATE drafts SET state = 'ready', problem = NULL, approved_by = NULL, "
                "approved_at = NULL, approved_how = NULL, revision = revision + 1, "
                "touched_at = ? WHERE id = ? AND state = 'saving'",
                (utcnow(), did),
            ),
            (
                "DELETE FROM save_steps WHERE draft_id = ? AND step IN ('trouble', 'bug', "
                "'wait') AND (SELECT state FROM drafts WHERE id = ?) = 'ready'",
                (did, did),
            ),
        ]
        if unsent:
            statements.append(
                (
                    "DELETE FROM save_steps WHERE draft_id = ? AND step = 'create' "
                    "AND outcome = 'started' AND homebox_id IS NULL "
                    "AND (SELECT state FROM drafts WHERE id = ?) = 'ready'",
                    (did, did),
                )
            )
        await self._db.execute_atomic(statements)
        raise _Gone

    async def _still_sure(self, did: str) -> None:
        """A draft approved as sure is looked at again before anything is made: a twin may have
        turned up since. Not sure any more goes back to `ready`."""
        if not await self._state.checker.check(did):
            raise HomeboxUnavailable("The duplicate check could not ask Homebox.")
        row = await self._db.fetchone(
            "SELECT value, checks, checked_rev, target_id FROM drafts "
            "WHERE id = ? AND state = 'saving'",
            (did,),
        )
        if row is None:
            raise _Gone
        if is_sure(
            checks=json.loads(row["checks"]),
            name=str(json.loads(row["value"]).get("name", "")),
            checked_rev=row["checked_rev"],
            target_id=row["target_id"],
        ):
            return
        await self._db.execute_atomic(
            [
                (
                    "UPDATE drafts SET state = 'ready', problem = ?, approved_by = NULL, "
                    "approved_at = NULL, approved_how = NULL, revision = revision + 1, "
                    "touched_at = ? WHERE id = ? AND state = 'saving'",
                    (NOT_SURE, utcnow(), did),
                ),
                (
                    "DELETE FROM save_steps WHERE draft_id = ? AND step IN ('trouble', 'bug', "
                    "'wait') AND (SELECT state FROM drafts WHERE id = ?) = 'ready'",
                    (did, did),
                ),
            ]
        )
        raise _Gone

    async def _new_tags(self, did: str, job: Job) -> None:
        """One `tag:{name}` step per tag the AI proposed: matched by name in Homebox first, so a
        retry (or a tag someone made meanwhile) is never made twice."""
        for name in job.value.get("new_tags", []):
            step = f"tag:{name}"
            if step in (await self._steps(did)):
                continue
            client = await self._client(job)
            found = next(
                (t for t in await client.tags() if t.name.casefold() == name.casefold()), None
            )
            if found is None:
                found = await client.create_tag(name)
                await self._db.execute(  # the picker and the AI's tag list must see it
                    "DELETE FROM collection_tags WHERE collection_id = ?", (job.collection_id,)
                )
            await self._db.execute(
                "INSERT INTO save_steps (draft_id, step, homebox_id, outcome, finished_at) "
                "VALUES (?, ?, ?, 'done', ?) ON CONFLICT (draft_id, step) DO UPDATE SET "
                "homebox_id = excluded.homebox_id, outcome = 'done', "
                "finished_at = excluded.finished_at",
                (did, step, found.id, utcnow()),
            )
            await self._progress(did)

    async def _new_tag_ids(self, did: str, job: Job) -> list[str]:
        steps = await self._steps(did)
        ids = []
        for name in job.value.get("new_tags", []):
            row = steps.get(f"tag:{name}")
            if row is not None and row["outcome"] == "done" and row["homebox_id"]:
                ids.append(row["homebox_id"])
        return ids

    async def _placed(self, did: str, item_id: str) -> None:
        """The update step, again whenever the place it sent is not the group's place now."""
        job = await self._load(did)
        row = (await self._steps(did)).get("update")
        if row is None or row["outcome"] != "done" or row["marker"] != job.place_id:
            await self._update(job, item_id)
            await self._db.execute(
                "INSERT INTO save_steps (draft_id, step, marker, outcome, finished_at) "
                "VALUES (?, 'update', ?, 'done', ?) ON CONFLICT (draft_id, step) DO UPDATE SET "
                "marker = excluded.marker, outcome = 'done', finished_at = excluded.finished_at",
                (did, job.place_id, utcnow()),
            )
            await self._progress(did)

    async def _wait_for_photos(self, did: str) -> None:
        """Photos still being prepared are waited for, from the first time they were: after
        `PHOTO_WAIT_S` the draft goes on without them."""
        row = await self._db.fetchone(
            "INSERT INTO save_steps (draft_id, step, outcome, started_at) "
            "VALUES (?, 'wait', 'started', ?) ON CONFLICT (draft_id, step) DO UPDATE SET "
            "step = step RETURNING started_at",
            (did, _stamp(self._clock())),
        )
        until = _moment(row["started_at"]) + PHOTO_WAIT_S
        now = self._clock()
        if now < until:
            raise _Later(min(now + PHOTO_POLL_S, until))

    async def _create(self, did: str, row: Any) -> str:
        job = await self._load(did)
        client = await self._client(job)
        if row is not None and row["outcome"] == "started":
            ready = _moment(row["started_at"]) + ADOPT_AFTER_S
            if self._clock() < ready:
                raise _Later(ready)  # the first try may still be on its way
            found = await self._find(client, row["marker"])
            if found is not None:
                await self._made(did, found)
                return found
            if job.approved_how == AUTO and not await self._gate_open(did):
                # Not found, and nobody wants it now. The create may still be in Homebox, so the
                # step stays: a later approval searches for the marker again before a second try.
                name = item_name(str(job.value.get("name", "")), str(job.value.get("size", "")))
                raise _Failed(CHECK_HOMEBOX.format(name=name))
            # Not there: one saver takes the second try (the row must still be as it was read).
            took = await self._db.fetchone(
                "UPDATE save_steps SET started_at = ? WHERE draft_id = ? AND step = 'create' "
                "AND outcome = 'started' AND started_at = ? RETURNING marker",
                (_stamp(self._clock()), did, row["started_at"]),
            )
            if took is None:
                raise _Later(self._clock() + ADOPT_AFTER_S)
        if job.place_id is None:
            raise _Failed(NO_PLACE)
        await self._place_exists(client, job)
        known = {t.id for t in await client.tags()}  # all that can fail comes before the record
        marker = row["marker"] if row is not None else MARKER.format(secrets.token_hex(8))
        if row is None:
            gate = (
                " AND EXISTS (SELECT 1 FROM drafts d JOIN sessions s ON s.id = d.session_id "
                "WHERE d.id = ? AND s.auto_save_by = d.approved_by "
                "AND d.created_at >= s.auto_save_at)"
                if job.approved_how == AUTO
                else ""
            )
            fresh = await self._db.fetchone(
                "INSERT INTO save_steps (draft_id, step, marker, outcome, started_at) "
                f"SELECT ?, 'create', ?, 'started', ? WHERE true{gate} "
                "ON CONFLICT DO NOTHING RETURNING marker",
                (did, marker, _stamp(self._clock()), *((did,) if gate else ())),
            )
            if fresh is None:
                if gate and not await self._gate_open(did):
                    await self._release(did)  # switched off meanwhile: nothing is made
                raise _Later(self._clock() + ADOPT_AFTER_S)  # someone else is making it
        item = NewItem(
            name=item_name(str(job.value.get("name", "")), str(job.value.get("size", ""))),
            description=self._description(job, marker),
            quantity=int(job.value.get("quantity", 1)),
            parent_id=job.place_id,
            manufacturer=str(job.value.get("manufacturer", "")),
            model_number=str(job.value.get("model_number", "")),
            tag_ids=[
                *[t["id"] for t in job.value.get("tags", []) if t["id"] in known],
                *await self._new_tag_ids(did, job),
            ],
        )
        try:
            item_id = await client.create_item(item)
        except HomeboxNotFound:
            raise _Failed(PLACE_GONE.format(path=" / ".join(job.place_path))) from None
        except HomeboxUnavailable as exc:
            if not exc.maybe_done:  # it never left: nothing to look for
                await self._db.execute(
                    "DELETE FROM save_steps WHERE draft_id = ? AND step = 'create' "
                    "AND outcome = 'started' AND marker = ? AND homebox_id IS NULL",
                    (did, marker),
                )
            raise
        await self._made(did, item_id)
        return item_id

    async def _place_exists(self, client: HomeboxClient, job: Job) -> None:
        try:
            await client.item(job.place_id or "")
        except HomeboxNotFound:
            raise _Failed(PLACE_GONE.format(path=" / ".join(job.place_path))) from None

    @staticmethod
    def _description(job: Job, marker: str | None) -> str:
        text = str(job.value.get("description", ""))
        if marker is None:
            return text[:DESCRIPTION_MAX]
        tail = f"\n\n{marker}"
        return text[: DESCRIPTION_MAX - len(tail)] + tail

    @staticmethod
    async def _find(client: HomeboxClient, marker: str) -> str | None:
        for row in await client.newest_items(NEWEST):
            if marker in str(row.get("description") or "") and isinstance(row.get("id"), str):
                return row["id"]
        return None

    async def _made(self, did: str, item_id: str) -> None:
        """The answer and the step's end in one statement."""
        await self._db.execute(
            "UPDATE save_steps SET homebox_id = ?, outcome = 'done', finished_at = ?, "
            "attempts = attempts + 1 WHERE draft_id = ? AND step = 'create'",
            (item_id, utcnow(), did),
        )

    async def _update(self, job: Job, item_id: str) -> None:
        """Send what the draft says now (an adopted item may be from an older try), drop the
        marker, and put the item at the draft's place. The rest is sent back as it was read."""
        client = await self._client(job)
        current = await client.item(item_id)
        known = {t.id for t in await client.tags()}
        changes: dict[str, Any] = {
            "name": item_name(str(job.value.get("name", "")), str(job.value.get("size", ""))),
            "quantity": int(job.value.get("quantity", 1)),
            "manufacturer": str(job.value.get("manufacturer", "")),
            "modelNumber": str(job.value.get("model_number", "")),
            "tagIds": [
                *[t["id"] for t in job.value.get("tags", []) if t["id"] in known],
                *await self._new_tag_ids(job.id, job),
            ],
            "description": self._description(job, None),
            "serialNumber": str(job.value.get("serial_number", "")),
            "notes": str(job.value.get("notes", "")),
        }
        if job.place_id is None:
            raise _Failed(NO_PLACE)
        if added := self._new_fields(job, current):
            changes["fields"] = [*(current.get("fields") or []), *added]
        parent = current.get("parent")
        if not isinstance(parent, dict) or parent.get("id") != job.place_id:
            changes["parentId"] = job.place_id
            if current.get("locationId") is not None:
                changes["locationId"] = job.place_id
        await client.update_item(item_id, current, changes)

    @staticmethod
    def _new_fields(job: Job, current: dict) -> list[dict[str, str]]:
        """Custom fields the draft carries that the item lacks, by name. One the item has is left
        as it is, whatever it holds."""
        have = {
            str(f.get("name", "")).strip().casefold()
            for f in current.get("fields") or []
            if isinstance(f, dict)
        }
        given = job.value.get("custom")
        if not isinstance(given, dict):
            return []
        return [
            {"name": str(n), "type": "text", "textValue": str(v)[:MAX_FIELD_VALUE]}
            for n, v in given.items()
            if v and str(n).strip().casefold() not in have
        ][:MAX_NEW_FIELDS]

    async def _photo_steps(self, job: Job) -> tuple[list[tuple[str, str, str]], int]:
        """(step, photo id, "crop" or "full") in the order they are sent, and how many photos
        of the group are still being prepared."""
        waiting = await self._db.fetchone(
            "SELECT COUNT(*) AS n FROM photos WHERE group_id = ? AND state = 'stored' "
            "AND deleted_at IS NULL AND purged_at IS NULL",
            (job.group_id,),
        )
        rows = await self._db.fetchall(
            "SELECT id, uploaded_by, seq, taken_at FROM photos WHERE group_id = ? "
            "AND state = 'ready' AND deleted_at IS NULL AND purged_at IS NULL",
            (job.group_id,),
        )
        shots = [Shot(r["id"], r["uploaded_by"], r["seq"], r["taken_at"]) for r in rows]
        ordered = [s.id for s, _ in order_photos(shots)]
        keep = ordered[:MAX_PHOTOS]
        if job.photo_id is not None and job.photo_id in ordered and job.photo_id not in keep:
            keep = [*keep[: MAX_PHOTOS - 1], job.photo_id]
            keep = [p for p in ordered if p in keep]
        plan: list[tuple[str, str, str]] = []
        if job.photo_id is not None and crop_of(job.box, job.crop) is not None:
            plan.append((f"photo:{job.photo_id}:crop", job.photo_id, "crop"))
        plan += [(f"photo:{p}", p, "full") for p in keep]
        return plan, waiting["n"]

    async def _photo(self, did: str, item_id: str, photo_id: str, kind: str, first: bool) -> bool:
        """True when the photo is on the item, False when it was left out on purpose."""
        job = await self._load(did)
        client = await self._client(job)
        name = f"{photo_id}-crop.jpg" if kind == "crop" else f"{photo_id}.jpg"
        current = await client.item(item_id)
        names = attachment_names(current)
        if name in names:
            return True
        data = await self._state.photos.read_picture(Ref(photo_id, job.session_id), "view")
        if data is None:
            if photo_id == job.photo_id:
                raise _Failed(PHOTO_GONE)
            return False  # another photo of the group, purged or still being made: skip it
        if kind == "crop":
            box = crop_of(job.box, job.crop)
            data = await asyncio.to_thread(cut, data, box) if box else None
            if data is None:
                return False  # too small to be worth sending: the whole photo is the main picture
            primary = True
        elif job.photo_id is None:  # made by hand: the first photo is the main one
            primary = first
        else:
            primary = photo_id == job.photo_id and f"{photo_id}-crop.jpg" not in names
        if job.target_id is not None:
            primary = False  # the item already has its main picture
        for shrinks in range(MAX_SHRINKS + 1):
            try:
                await client.attach_photo(item_id, name, data, primary=primary)
                return True
            except UploadTooLarge:
                if shrinks == MAX_SHRINKS:
                    raise _Failed(TOO_BIG) from None
                try:
                    data = await asyncio.to_thread(shrink, data, len(data) // 2)
                except TooSmall:
                    raise _Failed(TOO_BIG) from None

    async def _all_kept(self, did: str, item: dict) -> None:
        """Every photo sent is on the item. Homebox 0.27.1 can answer 201 and keep nothing, so
        the missing ones lose their steps and are sent again after a pause, a few times."""
        have = attachment_names(item)
        lost = []
        for step, row in (await self._steps(did)).items():
            if step.startswith("photo:") and row["outcome"] == "done":
                _, photo_id, *crop = step.split(":")
                name = f"{photo_id}-crop.jpg" if crop else f"{photo_id}.jpg"
                if name not in have:
                    lost.append((step, name))
        if not lost:
            return
        for step, _ in lost:  # a failed draft keeps nothing marked sent that Homebox lost
            await self._db.execute(
                "DELETE FROM save_steps WHERE draft_id = ? AND step = ?", (did, step)
            )
        row = await self._db.fetchone(
            "SELECT attempts FROM save_steps WHERE draft_id = ? AND step = 'photo-check'", (did,)
        )
        tried = row["attempts"] if row else 0
        if tried >= PHOTO_RECHECKS:
            raise _Failed(PHOTO_NOT_KEPT.format(n=len(lost)))
        log.warning(
            "Homebox did not keep %d photo(s) it answered for: %s",
            len(lost),
            ", ".join(n for _, n in lost),
        )
        await self._db.execute(
            "INSERT INTO save_steps (draft_id, step, outcome, attempts, started_at) "
            "VALUES (?, 'photo-check', 'started', 1, ?) ON CONFLICT (draft_id, step) DO UPDATE "
            "SET attempts = attempts + 1",
            (did, _stamp(self._clock())),
        )
        raise _Later(self._clock() + PHOTO_RECHECK_S)

    async def _finish(self, did: str, item_id: str, left_out: int = 0) -> None:
        job = await self._load(did)
        kept = asset = None
        made = await (await self._client(job)).item(item_id)
        await self._all_kept(did, made)  # raises _Later or _Failed for photos Homebox lost
        if job.target_id is None:  # an item whatsit made: remember how it looks, for undo
            kept = json.dumps(snapshot(made))
            asset = asset_of(made)
        note = None
        if left_out:
            text = STILL_PREPARING if left_out == 1 else STILL_PREPARING_MANY
            note = text.format(n=left_out)
        if "quantity-moved" in await self._steps(did):
            note = f"{QUANTITY_MOVED} {note}" if note else QUANTITY_MOVED
        now = utcnow()
        # Only while the group is still where the item was put: one statement decides. An item
        # that was there already has no place to keep.
        done = await self._db.fetchone(
            "UPDATE drafts SET state = 'saved', saved_at = ?, homebox_id = ?, problem = NULL, "
            "note = ?, saved_item = ?, asset_id = ?, undone_at = NULL, revision = revision + 1, "
            "touched_at = ? "
            "WHERE id = ? AND state = 'saving' "
            "AND (? OR (SELECT place_id FROM photo_groups g WHERE g.id = drafts.group_id) = ?) "
            "RETURNING id",
            (now, item_id, note, kept, asset, now, did, job.target_id is not None, job.place_id),
        )
        if done is None:
            raise _Later(self._clock())  # moved just now: put it there too
        await self._db.execute(
            "INSERT INTO save_steps (draft_id, step, outcome, finished_at) "
            "VALUES (?, 'done', 'done', ?) ON CONFLICT (draft_id, step) DO NOTHING",
            (did, now),
        )
        await label_on_save(self._state, did)  # never raises, never touches the network
        self._forget(did)
