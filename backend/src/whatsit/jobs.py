"""The worker that reads photo groups with the AI, one job per group, while shooting goes on.

Nothing here is imported by upload or shooting: they only call `touch` through app.state, and a
failing `touch` is theirs to log. A job's answer is never trusted beyond what `recognise` allows.
"""

import asyncio
import hashlib
import json
import logging
import random
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from uuid import uuid4

from whatsit.ai import AiError, Pause
from whatsit.ai.client import finish
from whatsit.codes import Code
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.labels.design import FAILURES as LABEL_FAILURES
from whatsit.labels.design import UNSURE as LABEL_UNSURE
from whatsit.labels.design import design
from whatsit.recognise import Item, hints_for, read, tags_for
from whatsit.recognise.correct import correct
from whatsit.services.ai import NAMES
from whatsit.sessions import find_group, find_photo, find_session, order_photos
from whatsit.spending import Paused, stamp, utc_now
from whatsit.users import get_user

log = logging.getLogger(__name__)

FIRST_WAIT_S = 6.0
MAX_WAIT_S = 60.0
AFTER_DELETE_S = 12.0  # Undo lasts 10
SWEEP_EVERY = timedelta(minutes=10)
YOUNG = timedelta(days=7)
MAX_PHOTOS = 6
MAX_TRIES = 3  # a photo that kills the process is given up on after this many takes
BUSY_S = (5, 10, 20, 40, 60)
UNREACHABLE_S = (30, 60, 120, 240, 480)
UNREACHABLE_LATER_S = 900
UNREACHABLE_GIVE_UP = timedelta(hours=2)
NO_CREDIT_S = 3600
GLITCH_S = (10, 60)
IDLE_S = 60.0
# A reading nobody asked for, in a batch shoot that is still open: it waits for Finish or Read now.
HELD = "(j.kind = 'recognise' AND j.asked = 0 AND s.ai_mode = 'batch' AND s.finished_at IS NULL)"

LIVE = "state IN ('queued', 'running')"
MONTHS = (
    "January February March April May June July August September October November December"
).split()
UNSURE = "AI couldn't make sense of this."
FAILURES = {
    "invalid_response": UNSURE,
    "rejected": UNSURE,
    "refusal": "AI declined to read this photo.",
    "truncated": "Too many things in one photo. Take it in parts.",
}
OPEN = ("ready", "approved", "save_failed")  # states a person may still change
PARTLY = (
    "NOT EXISTS (SELECT 1 FROM save_steps s WHERE s.draft_id = drafts.id "
    "AND s.step = 'create' AND s.outcome = 'done')"
)
CHANGED_WHILE = "Changed while correcting. Try again."
NOTHING_TO_CHANGE = "AI found nothing to change."
TOUCHED = "EXISTS (SELECT 1 FROM drafts WHERE group_id = ? AND touched_at IS NOT NULL)"


def value_of(item: Item) -> str:
    """What a draft keeps of an item the AI found."""
    return json.dumps(
        {
            "name": item.name,
            "description": item.description,
            "manufacturer": item.manufacturer,
            "model_number": item.model_number,
            "serial_number": item.serial_number,
            "size": item.size,
            "quantity": item.quantity,
            "tags": [{"id": t.id, "name": t.name} for t in item.tags],
            "new_tags": item.new_tags,
            "notes": item.notes,
            **({"custom": item.custom} if item.custom else {}),
        }
    )


async def apply_correction(
    db, draft_id: str, revision: int, items: list[Item], *, now: str | None = None
) -> list[str]:
    """One transaction: the first item replaces the draft, the rest follow it as new drafts, all
    touched, none checked. Only if nobody changed the draft since `revision` and a person may
    still change it; otherwise nothing happens and the list is empty. Returns the draft ids."""
    if not items:
        return []
    now = now or utcnow()
    first, rest = items[0], items[1:]
    value = value_of(first)
    ai_value = json.dumps({**json.loads(value), "correction": str(uuid4())})  # marks this change
    marks = ", ".join("?" for _ in OPEN)
    ours = "id = ? AND ai_value = ?"
    made = [str(uuid4()) for _ in rest]
    statements: list[tuple[str, tuple]] = [
        (
            "UPDATE drafts SET value = ?, ai_value = ?, photo_id = ?, box = ?, crop = NULL, "
            "checks = ?, checked_rev = NULL, duplicates = '[]', state = 'ready', problem = NULL, "
            "approved_by = NULL, approved_at = NULL, approved_how = NULL, "
            "revision = revision + 1, touched_at = ? "
            f"WHERE id = ? AND revision = ? AND state IN ({marks}) AND {PARTLY}",
            (
                value,
                ai_value,
                first.photo_id,
                None if first.box is None else json.dumps(first.box),
                json.dumps([*first.checks, "unchecked"]),
                now,
                draft_id,
                revision,
                *OPEN,
            ),
        )
    ]
    if rest:
        statements.append(
            (
                "UPDATE drafts SET position = position + ? WHERE group_id = "
                "(SELECT group_id FROM drafts WHERE id = ?) AND id != ? AND position > "
                f"(SELECT position FROM drafts WHERE {ours}) "
                f"AND EXISTS (SELECT 1 FROM drafts WHERE {ours})",
                (len(rest), draft_id, draft_id, draft_id, ai_value, draft_id, ai_value),
            )
        )
    for n, (new_id, item) in enumerate(zip(made, rest, strict=True), 1):
        text = value_of(item)
        statements.append(
            (
                "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, value, "
                "photo_id, box, checks, touched_at, created_at) "
                "SELECT ?, session_id, group_id, job_id, position + ?, ?, ?, ?, ?, ?, ?, ? "
                f"FROM drafts WHERE {ours}",
                (
                    new_id,
                    n,
                    text,
                    text,
                    item.photo_id,
                    None if item.box is None else json.dumps(item.box),
                    json.dumps([*item.checks, "unchecked"]),
                    now,
                    now,
                    draft_id,
                    ai_value,
                ),
            )
        )
    await db.execute_atomic(statements)
    row = await db.fetchone(f"SELECT 1 FROM drafts WHERE {ours}", (draft_id, ai_value))
    return [draft_id, *made] if row else []


class Shot(NamedTuple):
    id: str
    uploaded_by: int
    seq: int
    taken_at: str
    sha256: str


class Ref(NamedTuple):
    id: str
    session_id: str


def version_of(shots: list[Shot]) -> int:
    """Worked out from the ready, undeleted photos in order, so nothing can forget to raise it,
    and deleting then restoring a photo gets back the version already read."""
    text = "\n".join(f"{s.id}:{s.sha256}" for s in shots)
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8]) & (2**63 - 1)


def in_order(rows: list[Any]) -> list[Shot]:
    shots = [Shot(r["id"], r["uploaded_by"], r["seq"], r["taken_at"], r["sha256"]) for r in rows]
    return [s for s, _ in order_photos(shots)]


@dataclass
class Gate:
    reason: str
    fingerprint: tuple
    until: datetime | None  # a trial may go from then; None: until something changes
    since: datetime
    step: int = 0  # how many trials have failed


class Jobs:
    def __init__(
        self,
        state,
        *,
        clock: Callable[[], datetime] = utc_now,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._state = state  # db, settings, ai, photos, memberships; optionally pictures
        self._db = state.db
        self._clock = clock
        self._rng = rng
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._running: set[asyncio.Task[None]] = set()
        self._loop: asyncio.Task[None] | None = None
        self._next_sweep = datetime.min.replace(tzinfo=UTC)
        self._gate: Gate | None = None
        self._busy = 0
        self._trial: tuple[str, bool] | None = None  # (job, a tap's) testing a closed gate
        self._rejected = 0  # in a row
        self._ask_spent = False  # a tap gets one trial per pause
        self._tapped = False  # a tap is waiting for its trial
        self._glitches: dict[str, int] = {}

    # -- lifecycle ----------------------------------------------------------------------------

    async def recover(self) -> None:
        """What the last process left: `running` goes back to `queued`, the attempt kept."""
        now = stamp(self._clock())
        await self._db.execute_atomic(
            [
                (
                    "UPDATE jobs SET state = 'failed', problem = ?, finished_at = ? "
                    "WHERE state = 'running' AND attempts >= ?",
                    (UNSURE, now, MAX_TRIES),
                ),
                (  # no design is coming (given up on, or never queued): say so, so Try again works
                    "UPDATE labels SET state = 'failed', problem = ? WHERE state = 'designing' "
                    "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'label' "
                    "AND j.draft_id = labels.draft_id AND j.state IN ('queued', 'running'))",
                    (UNSURE,),
                ),
                ("UPDATE jobs SET state = 'queued' WHERE state = 'running'", ()),
            ]
        )
        await self._sweep()

    async def start(self) -> None:
        await self.recover()
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        """Calls are cancelled: each is marked lost and its attempt given back."""
        tasks = [t for t in (self._loop, *self._running) if t is not None]
        self._loop = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def wake(self) -> None:
        """Settings changed: a closed gate may open."""
        g = self._gate
        if g is not None and (
            g.reason in ("limit", "no_price")
            or (g.reason == "unreachable" and g.until is None)
            or g.fingerprint != self._fp()
        ):
            self._reset_gate()
        self._wake.set()

    def now(self) -> datetime:
        return self._clock()

    # -- what the gate says -------------------------------------------------------------------

    def gate(self) -> Pause | None:
        values = self._state.settings.get()
        try:
            self._state.ai.provider()
        except Paused:
            return Pause("ai_off", self.message("ai_off", values))
        g = self._gate
        return None if g is None else Pause(g.reason, self.message(g.reason, values))  # type: ignore[arg-type]

    def find_gate(self) -> Pause | None:
        """What stops Find: only a pause that will still hold. Others get one try."""
        pause = self.gate()
        if pause is None or pause.reason in ("unreachable", "no_credit"):
            return None
        if pause.reason == "busy":
            g = self._gate
            if g is not None and g.until is not None and self._clock() >= g.until:
                return None
        return pause

    def fingerprint(self) -> tuple:
        """The provider, model and key a call is made under."""
        return self._fp()

    def answered(self, fp: tuple | None = None) -> None:
        """A call outside the queue got through: trouble reaching or paying the service is over,
        but a pause that is still running its course stays. A call made under other settings
        than the current ones says nothing about them."""
        if fp is not None and self._fp() != fp:
            return
        g = self._gate
        if g is not None and g.reason in ("busy", "unreachable", "no_credit"):
            if g.until is not None and self._clock() < g.until:
                return
        if self._gate is not None:
            self._contact(rejected=False)
            if self._gate and self._gate.reason == "limit":
                self._gate = None  # a call settled: money may be free again

    def paused_outside(self, reason: str, fp: tuple | None = None) -> None:
        """A call outside the queue found the spending limit or a missing price: close the gate as
        a job would, so the page and the queue agree. Nothing if the settings changed meanwhile."""
        if fp is not None and self._fp() != fp:
            return
        now = self._clock()
        if reason == "limit":
            end = datetime(now.year + now.month // 12, now.month % 12 + 1, 1, tzinfo=UTC)
            self._close("limit", end, self._fp())
        elif reason == "no_price":
            self._close("no_price", None, self._fp())

    def message(self, reason: str, values=None) -> str:
        values = values or self._state.settings.get()
        service = NAMES.get(values.ai_provider or "", "The AI service")
        service = service[0].upper() + service[1:]
        compat = values.ai_provider == "openai_compat"
        if reason == "limit":
            month = MONTHS[self._clock().month % 12]  # the next one
            return (
                f"This month's AI limit is reached. Reading starts again on 1 {month}, "
                "or when the limit is raised."
            )
        return {
            "ai_off": "AI isn't set up, so photos aren't read. Your photos are safe.",
            "no_price": f"{service} has no price for this model. Add one in Settings.",
            "bad_key": f"{service} no longer accepts the key.",
            "no_credit": (
                "The account at your OpenAI-compatible server has no credit left."
                if compat
                else f"The {service} account has no credit left."
            ),
            "unsupported": "This model can't read photos. Choose another in Settings.",
            "unreachable": f"Can't reach {service}. Trying again by itself.",
            "busy": f"{service} is busy. Carrying on in a moment.",
        }[reason]

    def _fp(self) -> tuple:
        v = self._state.settings.get()
        extra = {
            "anthropic": v.anthropic_key,
            "openai": v.openai_key,
            "gemini": v.gemini_key,
            "ollama": v.ollama_url,
            "openai_compat": (v.compat_url, v.compat_key),
        }.get(v.ai_provider or "")
        return (v.ai_provider, v.ai_model, extra)

    def _reset_gate(self) -> None:
        self._gate = None
        self._ask_spent = False
        self._busy = 0
        self._trial = None
        self._rejected = 0

    def _close(self, reason: str, until: datetime | None, fp: tuple, step: int = 0) -> None:
        self._ask_spent = False  # a new pause: a tap gets its trial again
        since = self._gate.since if self._gate and self._gate.reason == reason else self._clock()
        self._gate = Gate(reason, fp, until, since, step)

    # -- queueing -----------------------------------------------------------------------------

    def _wait(self, seconds: float) -> float:
        """Waits get 20% either way, at random."""
        return seconds * (0.8 + 0.4 * self._rng())

    async def _ready(self, group_id: str) -> list[Shot]:
        return in_order(
            await self._db.fetchall(
                "SELECT id, sha256, uploaded_by, seq, taken_at FROM photos "
                "WHERE group_id = ? AND state = 'ready' AND deleted_at IS NULL "
                "AND purged_at IS NULL",
                (group_id,),
            )
        )

    async def readable(self, group_id: str) -> int:
        return len(await self._ready(group_id))

    def _supersede(self, group_id: str, now: datetime) -> tuple[str, tuple]:
        return (
            f"UPDATE jobs SET state = 'superseded', finished_at = ? "
            f"WHERE group_id = ? AND kind = 'recognise' AND {LIVE}",
            (stamp(now), group_id),
        )

    def _new(
        self, group_id: str, version: int, person: int, now: datetime, run_after: datetime, asked
    ) -> tuple[str, tuple]:
        return (
            "INSERT INTO jobs (id, kind, group_id, version, person_id, state, asked, attempts, "
            "run_after, photo_ids, created_at) VALUES (?, 'recognise', ?, ?, ?, 'queued', ?, 0, "
            "?, '[]', ?)",
            (str(uuid4()), group_id, version, person, int(asked), stamp(run_after), stamp(now)),
        )

    async def touch(self, group_id: str) -> None:
        """Its photos may have changed. Safe to repeat."""
        async with self._lock:
            await self._touch(group_id)
        self._wake.set()

    async def on_photo_ready(self, photo_id: str) -> None:
        """Picture worker hook: it gets a photo, the reader works by group."""
        photo = await find_photo(self._db, photo_id)
        if photo is not None:
            await self.touch(photo.group_id)

    async def _touch(self, group_id: str) -> None:
        group = await find_group(self._db, group_id)
        if group is None:
            return
        now = self._clock()
        shots = await self._ready(group_id)
        if not shots:
            await self._db.execute(*self._supersede(group_id, now))
            return
        touched = await self._db.fetchone(f"SELECT {TOUCHED} AS yes", (group_id,))
        if touched["yes"]:  # a person's drafts win: only their tap reads this group again
            await self._db.execute(*self._supersede_unasked(group_id, now))
            return
        version = version_of(shots)
        rows = await self._db.fetchall(
            "SELECT state, version, attempts, asked FROM jobs "
            "WHERE group_id = ? AND kind = 'recognise' ORDER BY created_at, rowid",
            (group_id,),
        )
        # Read already: failed, queued or running for this version, or the newest read of all.
        # An older read is not enough: a later one has replaced its drafts.
        done = [r for r in rows if r["state"] == "done"]
        newest = done[-1] if done else None
        mine = [
            r
            for r in rows
            if r["version"] == version
            and (r["state"] in ("queued", "running", "failed") or r is newest)
        ]
        live = [r for r in rows if r["state"] in ("queued", "running")]
        live_other_rows = [r for r in live if r not in mine]
        live_other = bool(live_other_rows)
        tapped = any(r["asked"] for r in live_other_rows)
        if mine and not tapped:
            if live_other:  # undone: what was waiting was for a version nobody has now
                await self._db.execute_atomic(
                    [self._supersede_other(group_id, version, now), self._prune(group_id)]
                )
            return
        asked = any(r["asked"] for r in live)  # a person's tap is not lost to a newer photo
        if group.created_at < stamp(now - YOUNG) and not asked:  # only a person's tap reads these
            if live_other:
                await self._db.execute(*self._supersede(group_id, now))
            return
        reads = sum(1 for r in rows if r["attempts"] > 0)
        wait = self._wait(min(FIRST_WAIT_S * 2 ** min(reads, 4), MAX_WAIT_S))
        deleted = await self._db.fetchone(
            "SELECT 1 FROM photos WHERE group_id = ? AND deleted_at >= ? LIMIT 1",
            (group_id, stamp(now - timedelta(seconds=AFTER_DELETE_S))),
        )
        if deleted:
            wait = max(wait, AFTER_DELETE_S)
        await self._db.execute_atomic(
            [
                self._supersede(group_id, now),
                self._new(
                    group_id,
                    version,
                    shots[-1].uploaded_by,
                    now,
                    now + timedelta(seconds=wait),
                    asked,
                ),
                self._prune(group_id),
            ]
        )
        self._reset_if_stopped()

    def _prune(self, group_id: str) -> tuple[str, tuple]:
        """A job that never ran and gave no drafts leaves nothing worth keeping."""
        return (
            "DELETE FROM jobs WHERE group_id = ? AND state = 'superseded' AND attempts = 0 "
            "AND NOT EXISTS (SELECT 1 FROM drafts WHERE job_id = jobs.id)",
            (group_id,),
        )

    def _supersede_unasked(self, group_id: str, now: datetime) -> tuple[str, tuple]:
        return (
            f"UPDATE jobs SET state = 'superseded', finished_at = ? "
            f"WHERE group_id = ? AND kind = 'recognise' AND asked = 0 AND {LIVE}",
            (stamp(now), group_id),
        )

    def _supersede_other(self, group_id: str, version: int, now: datetime) -> tuple[str, tuple]:
        return (
            f"UPDATE jobs SET state = 'superseded', finished_at = ? WHERE group_id = ? "
            f"AND kind = 'recognise' AND version != ? AND {LIVE}",
            (stamp(now), group_id, version),
        )

    def _reset_if_stopped(self) -> None:
        """A photo arrives (or a button is pressed): an outage that was given up on is tried."""
        if self._gate and self._gate.reason == "unreachable" and self._gate.until is None:
            self._reset_gate()

    async def ask(self, group_id: str, person_id: int) -> None:
        """A person pressed the button: read now, and whatever was closed gets another try."""
        async with self._lock:
            shots = await self._ready(group_id)
            if shots:
                now = self._clock()
                await self._db.execute_atomic(
                    [
                        self._supersede(group_id, now),
                        self._new(group_id, version_of(shots), person_id, now, now, 1),
                    ]
                )
                g = self._gate
                if g and (
                    g.reason in ("bad_key", "unsupported", "no_price")
                    or (g.reason == "unreachable" and g.until is None)
                ):
                    self._reset_gate()  # "Try again"; otherwise the asked job is the one trial
                elif g and not self._ask_spent:
                    self._tapped = True
        self._wake.set()

    async def queue_correction(
        self, draft_id: str, group_id: str, revision: int, words: str, person_id: int
    ) -> None:
        """A person's words about one draft: read the group's photos again with them, now. One at
        a time for a group. Raises 409 `busy`, or 422 when there is nothing to read."""
        async with self._lock:
            shots = await self._ready(group_id)
            if not shots:
                raise ApiError(422, "no_photos", "There are no photos to read yet.")
            now = self._clock()
            try:
                await self._db.execute(
                    "INSERT INTO jobs (id, kind, group_id, version, person_id, state, asked, "
                    "attempts, run_after, photo_ids, created_at, draft_id, words, draft_rev) "
                    "VALUES (?, 'correct', ?, ?, ?, 'queued', 1, 0, ?, '[]', ?, ?, ?, ?)",
                    (
                        str(uuid4()),
                        group_id,
                        version_of(shots),
                        person_id,
                        stamp(now),
                        stamp(now),
                        draft_id,
                        words,
                        revision,
                    ),
                )
            except sqlite3.IntegrityError:
                raise ApiError(409, "busy", "Wait for the last correction in this photo.") from None
        self._wake.set()

    async def queue_label(
        self, draft_id: str, group_id: str, revision: int, words: str | None, person_id: int
    ) -> None:
        """Design the label of a saved item, now: always asked, version 0. One at a time for a
        draft. Raises 409 `busy`."""
        now = stamp(self._clock())
        try:
            await self._db.execute(
                "INSERT INTO jobs (id, kind, group_id, version, person_id, state, asked, "
                "attempts, run_after, photo_ids, created_at, draft_id, words, draft_rev) "
                "VALUES (?, 'label', ?, 0, ?, 'queued', 1, 0, ?, '[]', ?, ?, ?, ?)",
                (str(uuid4()), group_id, person_id, now, now, draft_id, words, revision),
            )
        except sqlite3.IntegrityError:
            raise ApiError(409, "busy", "Wait for this label to finish.") from None
        self._wake.set()

    async def _sweep(self) -> None:
        now = self._clock()
        self._next_sweep = now + SWEEP_EVERY
        for row in await self._db.fetchall(
            "SELECT id FROM photo_groups WHERE created_at >= ?", (stamp(now - YOUNG),)
        ):
            try:
                async with self._lock:
                    await self._touch(row["id"])
            except Exception as exc:
                log.warning("could not queue a reading: %s", type(exc).__name__)

    # -- the loop -----------------------------------------------------------------------------

    async def _forever(self) -> None:
        while True:
            self._wake.clear()
            looked = self._clock()  # what the tick sees, and what the look ahead measures from
            try:
                await self.tick()
                delay = await self._delay(looked)
            except Exception as exc:  # never let the worker end
                log.warning("the reading worker stumbled: %s", type(exc).__name__)
                delay = IDLE_S
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
            except TimeoutError:
                pass

    async def _delay(self, now: datetime) -> float:
        """How long to sleep: until a job falls due, a gate opens or the sweep. Measured from the
        moment the tick looked, so a job that fell due since then is tried again at once."""
        times = [self._next_sweep]
        if self._gate and self._gate.until:
            times.append(self._gate.until)
        row = await self._db.fetchone(
            "SELECT MIN(j.run_after) AS at FROM jobs j JOIN photo_groups g ON g.id = j.group_id "
            "JOIN sessions s ON s.id = g.session_id "
            f"WHERE j.state = 'queued' AND j.run_after > ? AND NOT {HELD}",
            (stamp(now),),
        )
        if row and row["at"]:
            times.append(datetime.fromisoformat(row["at"]))
        ahead = [(t - now).total_seconds() for t in times if t > now]
        return max(0.05, min([IDLE_S, *ahead]))

    def _mode(self, now: datetime) -> str | None:
        """'all', 'trial' (one job, to see if it works again), or None."""
        g = self._gate
        if g is None:
            return "all"
        if g.until is None:
            return None
        if now < g.until:
            tapped = self._tapped and g.reason in ("busy", "limit", "no_credit", "unreachable")
            return "ask" if tapped else None
        if g.reason in ("unreachable", "no_credit"):
            return None if self._trial else "trial"
        self._reset_gate()  # busy, limit: the time is up
        return "all"

    async def tick(self) -> None:
        """Do what is due: sweep, then start as many jobs as the service takes at once."""
        now = self._clock()
        if now >= self._next_sweep:
            await self._sweep()
        try:
            provider = self._state.ai.provider()
        except Paused:
            return
        mode = self._mode(now)
        room = provider.at_once - len(self._running)
        if mode == "ask" and (self._trial is not None or self._ask_spent):
            return
        if mode in ("trial", "ask"):
            room = min(room, 1)
        while room > 0 and mode is not None:
            job = await self._take(now, asked_only=mode == "ask")
            if job is None:
                return
            if mode in ("trial", "ask"):
                self._trial = (job["id"], mode == "ask")
                if mode == "ask":
                    self._ask_spent, self._tapped = True, False
                mode = None
            task = asyncio.create_task(self._run(job))
            self._running.add(task)
            task.add_done_callback(self._ended)
            room -= 1

    def _ended(self, task: asyncio.Task) -> None:
        self._running.discard(task)
        self._wake.set()

    async def drain(self, *, limit: int = 300) -> None:
        """For tests: tick until nothing is running and nothing more can start. A worker that
        never settles fails after `limit` rounds instead of hanging."""
        for _ in range(limit):
            await self.tick()
            if not self._running:
                return
            await asyncio.wait(set(self._running), return_when=asyncio.FIRST_COMPLETED)
        raise AssertionError(f"the worker had not settled after {limit} rounds")

    async def _take(self, now: datetime, *, asked_only: bool = False) -> Any:
        """The oldest due job, taken by one UPDATE that only works while it is still queued."""
        for _ in range(5):
            row = await self._db.fetchone(
                "SELECT j.id FROM jobs j JOIN photo_groups g ON g.id = j.group_id "
                "JOIN sessions s ON s.id = g.session_id "
                "WHERE j.state = 'queued' AND j.kind IN ('recognise', 'correct', 'label') "
                f"AND j.attempts < ? AND NOT {HELD} "
                "AND (j.run_after IS NULL OR j.run_after <= ?) "
                f"AND (j.asked = 1 OR g.created_at >= ?){' AND j.asked = 1' if asked_only else ''} "
                "ORDER BY (j.kind = 'label'), "
                f"j.created_at {'DESC' if asked_only else ''}, "
                f"j.rowid {'DESC' if asked_only else ''} LIMIT 1",
                (MAX_TRIES, stamp(now), stamp(now - YOUNG)),
            )
            if row is None:
                return None
            got = await self._db.fetchall(
                "UPDATE jobs SET state = 'running', attempts = attempts + 1 "
                "WHERE id = ? AND state = 'queued' RETURNING *",
                (row["id"],),
            )
            if got:
                return got[0]
        return None

    # -- one job ------------------------------------------------------------------------------

    async def _run(self, job: Any) -> None:
        fp = self._fp()
        try:
            await self._work(job, fp)
        except asyncio.CancelledError:  # a clean stop: it costs no attempt
            await finish(self._requeue(job["id"]))
            raise
        except Exception as exc:
            log.warning("a reading failed unexpectedly: %s", type(exc).__name__)
            await self._glitch(job)
        finally:
            if self._trial and self._trial[0] == job["id"]:
                self._trial = None

    async def _requeue(self, job_id: str, *, after: datetime | None = None) -> None:
        await self._db.execute(
            "UPDATE jobs SET state = 'queued', attempts = MAX(attempts - 1, 0), "
            "run_after = COALESCE(?, run_after) WHERE id = ? AND state = 'running'",
            (None if after is None else stamp(after), job_id),
        )

    async def _end(self, job_id: str, state: str, problem: str | None = None) -> None:
        await self._db.execute(
            "UPDATE jobs SET state = ?, problem = ?, finished_at = ? "
            "WHERE id = ? AND state = 'running'",
            (state, problem, stamp(self._clock()), job_id),
        )
        if problem is not None:  # a label says why it has no design
            await self._db.execute(
                "UPDATE labels SET state = 'failed', problem = ? WHERE state = 'designing' "
                "AND draft_id = (SELECT draft_id FROM jobs WHERE id = ? AND kind = 'label')",
                (problem, job_id),
            )
        if problem is not None:  # a correction says why it changed nothing, on its draft
            await self._db.execute(
                "UPDATE drafts SET problem = ? WHERE state = 'ready' AND id = "
                "(SELECT draft_id FROM jobs WHERE id = ? AND kind = 'correct')",
                (problem, job_id),
            )

    async def _glitch(self, job: Any) -> None:
        n = self._glitches[job["id"]] = self._glitches.get(job["id"], 0) + 1
        if n > len(GLITCH_S):
            self._glitches.pop(job["id"], None)
            await self._end(job["id"], "failed", UNSURE)
        else:
            after = self._clock() + timedelta(seconds=self._wait(GLITCH_S[n - 1]))
            await self._requeue(job["id"], after=after)

    async def _work_label(self, job: Any, fp: tuple) -> None:
        try:
            outcome, problem = await design(self._state, job)
        except AiError as exc:
            if exc.kind in FAILURES or exc.kind == "unsupported":
                # text-only calls say nothing about reading photos: no count, no gate
                await self._end(job["id"], "failed", LABEL_FAILURES.get(exc.kind, LABEL_UNSURE))
            else:
                await self._failed_call(job, exc, fp)
            return
        except Paused as stop:
            await self._paused(job, stop, fp)
            return
        await self._end(job["id"], outcome, problem)
        self._glitches.pop(job["id"], None)
        if outcome != "superseded":
            self._contact(rejected=False)
            if self._gate and self._gate.reason == "limit":
                self._gate = None  # a call settled: money may be free again

    async def _work(self, job: Any, fp: tuple) -> None:
        if job["kind"] == "label":
            await self._work_label(job, fp)
            return
        db, state = self._db, self._state
        group = await find_group(db, job["group_id"])
        session = await find_session(db, group.session_id) if group else None
        if group is None or session is None:
            await self._end(job["id"], "superseded")
            return
        if not job["asked"] and (await db.fetchone(f"SELECT {TOUCHED} AS yes", (group.id,)))["yes"]:
            await self._end(job["id"], "superseded")  # a person's drafts win
            return
        shots = await self._ready(group.id)
        if not shots:
            await self._end(job["id"], "superseded")
            return
        sent = shots[:MAX_PHOTOS]
        pictures = []
        for shot in sent:
            data = await state.photos.read_picture(Ref(shot.id, group.session_id), "view")
            if data is None:  # made again; the job is made again when it is ready
                await db.execute(
                    "UPDATE photos SET state = 'stored' WHERE id = ? AND state = 'ready'",
                    (shot.id,),
                )
                if getattr(state, "pictures", None) is not None:
                    state.pictures.wake()
                await self._end(job["id"], "superseded")
                return
            pictures.append((shot.id, data))
        await db.execute(
            "UPDATE jobs SET photo_ids = ? WHERE id = ?",
            (json.dumps([s.id for s in sent]), job["id"]),
        )
        person = await get_user(db, job["person_id"]) if job["person_id"] is not None else None
        tags = await tags_for(state, person, session.collection_id) if person else None
        hints = await self._hints(person, session.collection_id, sent)
        draft = None
        if job["kind"] == "correct":
            draft = await db.fetchone(
                "SELECT value, revision, state FROM drafts WHERE id = ?", (job["draft_id"],)
            )
            if draft is None or person is None:
                await self._end(job["id"], "superseded")
                return
            if draft["revision"] != job["draft_rev"] or draft["state"] not in OPEN:
                await self._end(job["id"], "superseded", CHANGED_WHILE)  # no money for a dead end
                return
        try:
            if draft is not None:
                items = await correct(
                    state.ai,
                    pictures,
                    tags,
                    json.loads(draft["value"]),
                    job["words"],
                    person_id=person.id,
                    group_id=group.id,
                    hints=hints,
                )
            else:
                items = await read(
                    state.ai,
                    pictures,
                    tags,
                    person_id=job["person_id"],
                    group_id=group.id,
                    hints=hints,
                )
        except AiError as exc:
            await self._failed_call(job, exc, fp)
            return
        except Paused as stop:
            await self._paused(job, stop, fp)
            return
        if draft is not None:
            await self._finish_correction(job, items)
        else:
            await self._finish(job, group.id, group.session_id, items)
        self._glitches.pop(job["id"], None)
        self._contact(rejected=False)
        if self._gate and self._gate.reason == "limit":
            self._gate = None  # a call settled: money may be free again

    async def _hints(self, person: Any, collection_id: str, sent: list[Any]) -> list[str]:
        """Product lookups for the barcodes on the photos sent, as sentences. Never raises."""
        photos: list[tuple[int, list[Code]]] = []
        for n, shot in enumerate(sent, 1):
            row = await self._db.fetchone("SELECT codes FROM photos WHERE id = ?", (shot.id,))
            try:
                found = [Code(c["format"], c["text"]) for c in json.loads(row["codes"])]
            except (TypeError, ValueError, KeyError):
                found = []
            if found:
                photos.append((n, found))
        if not photos:
            return []
        return await hints_for(self._state, person, collection_id, photos, now=self._clock())

    def _contact(self, *, rejected: bool) -> None:
        """The service answered, so trouble reaching it or paying it is over."""
        self._rejected = self._rejected + 1 if rejected else 0
        self._busy = 0
        self._ask_spent = False
        if self._gate and self._gate.reason in ("busy", "unreachable", "no_credit"):
            self._gate = None

    async def _failed_call(self, job: Any, exc: AiError, fp: tuple) -> None:
        kind, now = exc.kind, self._clock()
        if kind in FAILURES:
            await self._end(job["id"], "failed", FAILURES[kind])
            if kind == "rejected" and self._fp() != fp:
                return  # the old settings' rejection says nothing about the new
            self._contact(rejected=kind == "rejected")
            if self._rejected >= 3:
                self._close("unsupported", None, fp)
            return
        mine = self._trial is not None and self._trial[0] == job["id"]
        trial, tap = mine and not self._trial[1], mine and self._trial[1]
        if self._fp() != fp:  # the settings changed under this call: nothing is learned
            await self._requeue(job["id"])
            return
        g = self._gate
        if kind == "rate_limit":
            if not (g and g.reason == "busy" and g.until and now < g.until):
                self._busy += 1
            if exc.retry_after is not None:
                wait = exc.retry_after * (1 + 0.2 * self._rng())
            else:
                wait = self._wait(BUSY_S[min(self._busy - 1, len(BUSY_S) - 1)])
            until = now + timedelta(seconds=wait)
            if g and g.reason == "busy" and g.until:
                until = max(until, g.until)
            self._close("busy", until, fp)
        elif kind == "connection":
            if tap or (g and g.reason == "unreachable" and not trial):
                pass  # a tap's trial, or others that were already out when it closed
            else:
                until, step = self._next_trial(now, g, trial)
                self._close("unreachable", until, fp, step)
        elif kind == "credit":
            if not tap:  # a tap's trial does not move the hour on
                self._close("no_credit", now + timedelta(seconds=self._wait(NO_CREDIT_S)), fp)
        else:  # auth, unsupported
            self._close("bad_key" if kind == "auth" else "unsupported", None, fp)
        if tap:
            self._ask_spent = True  # still the same pause: no second tap trial
        await self._requeue(job["id"])

    def _next_trial(self, now: datetime, g: Gate | None, trial: bool):
        """(when the next trial may go, how many have failed); None: given up after two hours."""
        if g is None or g.reason != "unreachable":
            return now + timedelta(seconds=self._wait(UNREACHABLE_S[0])), 0
        if now - g.since >= UNREACHABLE_GIVE_UP:
            return None, g.step
        step = g.step + 1 if trial else g.step
        seconds = UNREACHABLE_S[step] if step < len(UNREACHABLE_S) else UNREACHABLE_LATER_S
        return now + timedelta(seconds=self._wait(seconds)), step

    async def _paused(self, job: Any, stop: Paused, fp: tuple) -> None:
        now = self._clock()
        if stop.reason == "limit":
            end = datetime(now.year + now.month // 12, now.month % 12 + 1, 1, tzinfo=UTC)
            if self._fp() == fp:
                self._close("limit", end, fp)
        elif stop.reason == "no_price" and self._fp() == fp:
            self._close("no_price", None, fp)
        await self._requeue(job["id"])  # ai_off needs no gate: it is read from the settings

    async def _finish_correction(self, job: Any, items: list[Item]) -> None:
        if not items:
            await self._end(job["id"], "done", NOTHING_TO_CHANGE)
            return
        made = await apply_correction(
            self._db, job["draft_id"], job["draft_rev"], items, now=stamp(self._clock())
        )
        if made:
            await self._end(job["id"], "done")
            if checker := getattr(self._state, "checker", None):
                checker.wake()
        else:  # a person got there first, or merged or skipped it: theirs stands
            await self._end(job["id"], "superseded", CHANGED_WHILE)

    async def _finish(self, job: Any, group_id: str, session_id: str, items: list[Item]) -> None:
        """One transaction: drafts go in only while the job is still `running` and, for a job
        nobody asked for, no person has touched a draft here. Then the job is done."""
        now = stamp(self._clock())
        live = "EXISTS (SELECT 1 FROM jobs WHERE id = ? AND state = 'running')"
        open_ = f"(? = 1 OR NOT {TOUCHED})"
        asked = job["asked"]
        gate = (job["id"], asked, group_id)
        statements: list[tuple[str, tuple]] = [
            (
                "DELETE FROM drafts WHERE group_id = ? AND job_id IS NOT NULL "
                f"AND touched_at IS NULL AND {live} AND {open_}",
                (group_id, *gate),
            )
        ]
        for item in items:
            value = value_of(item)
            statements.append(
                (
                    "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, "
                    "value, photo_id, box, checks, created_at) "
                    "SELECT ?, ?, ?, ?, (SELECT COALESCE(MAX(position) + 1, 0) FROM drafts "
                    f"WHERE group_id = ?), ?, ?, ?, ?, ?, ? WHERE {live} AND {open_}",
                    (
                        str(uuid4()),
                        session_id,
                        group_id,
                        job["id"],
                        group_id,
                        value,
                        value,
                        item.photo_id,
                        None if item.box is None else json.dumps(item.box),
                        json.dumps([*item.checks, "unchecked"]),
                        now,
                        *gate,
                    ),
                )  # fmt: skip
            )
        statements.append(
            (
                "UPDATE jobs SET state = CASE WHEN ? = 0 AND "
                f"{TOUCHED} THEN 'superseded' ELSE 'done' END, finished_at = ? "
                "WHERE id = ? AND state = 'running'",
                (asked, group_id, now, job["id"]),
            )
        )
        await self._db.execute_atomic(statements)
        if checker := getattr(self._state, "checker", None):
            checker.wake()
