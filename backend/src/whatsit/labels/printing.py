"""Printing the labels a person chose, in the order the items were shot, 100 at a time.

`_send` is the only call to the label maker's `print`. It is reached from `print_labels` (the first
batch) and `refresh` (the next ones). Printing still starts only on Print: `print_labels` is called
only from the print route. `PrintMover` only carries on prints that already exist, by calling
`refresh` for each, so a long print goes on without anyone watching the page. A batch is
claimed in the database before it is sent, so two pollers never send it twice, and a send that
may have reached the label maker is never repeated.
"""

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from whatsit.db import Database, utcnow
from whatsit.errors import ApiError
from whatsit.labelmaker_client import MAX_LABELS, LabelMaker, LabelMakerError, Rejected
from whatsit.labels.design import SAVED, LabelRow, _row, session_labels
from whatsit.schemas import Print, Tape, User

log = logging.getLogger(__name__)

LIVE = ("sending", "printing")
BUSY = ApiError(409, "printing", "Wait for the printing that is running to finish.")
NOTHING = ApiError(422, "nothing_to_print", "Tick a label that is ready first.")
STALE = ApiError(409, "stale", "The tape changed. Open the labels again.")
OFF = "Connect the label maker first."
UNREACHABLE = "Can't reach the label maker. Try again."
MAYBE = "The label maker may have printed some of these. Check before printing again."
NOT_STARTED = "The print didn't start. Nothing was sent. Try again."
FAILED = "The label maker did not print these. Check it and try again."
LOST = "Lost touch with the label maker. Check before printing again."

VISIBLE = (
    f"{SAVED} AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id = d.photo_id "
    "AND p.deleted_at IS NOT NULL)"
)
STUCK_S = 120  # well past the label maker client's own send timeout
SHEET = "g.created_at, d.group_id, d.position, d.created_at, d.id"


def as_print(row: Any, by: str) -> Print:
    return Print(
        id=row["id"],
        by=by,
        state=row["state"],
        label_ids=json.loads(row["label_ids"]),
        printed_ids=json.loads(row["printed_ids"]),
        problem=row["problem"],
        created_at=row["created_at"],
    )


async def _print(db: Database, print_id: str) -> Print | None:
    row = await db.fetchone(
        "SELECT p.*, u.name AS by_name FROM prints p JOIN users u ON u.id = p.by_user "
        "WHERE p.id = ?",
        (print_id,),
    )
    return as_print(row, row["by_name"]) if row else None


async def print_order(db: Database, rows: list[LabelRow]) -> list[LabelRow]:
    """The rows in the order the items were shot: the sheet's own order."""
    if not rows:
        return []
    marks = ",".join("?" * len(rows))
    ranked = await db.fetchall(
        "SELECT l.id FROM labels l JOIN drafts d ON d.id = l.draft_id "
        f"JOIN photo_groups g ON g.id = d.group_id WHERE l.id IN ({marks}) ORDER BY {SHEET}",
        tuple(r.id for r in rows),
    )
    by_id = {r.id: r for r in rows}
    return [by_id[r["id"]] for r in ranked]


async def _printable(db: Database, ids: list[str]) -> list[LabelRow]:
    """Of these labels, the ones that still have a design and a saved item whose photo is there,
    in the order given."""
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = await db.fetchall(
        "SELECT l.* FROM labels l JOIN drafts d ON d.id = l.draft_id "
        f"WHERE l.id IN ({marks}) AND l.definition IS NOT NULL AND {VISIBLE}",
        tuple(ids),
    )
    by_id = {r["id"]: _row(r) for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def _maker(state) -> LabelMaker | None:
    values = state.settings.get()
    if not values.labelmaker_url or not values.labelmaker_key:
        return None
    return LabelMaker(values.labelmaker_url, values.labelmaker_key)


async def _fail(db: Database, print_id: str, problem: str) -> None:
    await db.execute(
        "UPDATE prints SET state = 'failed', problem = ?, finished_at = ? "
        "WHERE id = ? AND state IN ('sending', 'printing')",
        (problem, utcnow(), print_id),
    )


async def _release(db: Database, session_id: str) -> None:
    """A print whose batch was claimed but never sent or recorded (the sender died) is let go
    after `STUCK_S`, as failed and maybe printed; one never claimed, as not started. Nothing is
    sent again."""
    old = (datetime.now(UTC) - timedelta(seconds=STUCK_S)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    rows = await db.fetchall(
        "SELECT id FROM prints WHERE session_id = ? AND state IN ('sending', 'printing') "
        "AND json_array_length(lm_jobs) < MAX(next_chunk, 1) "
        "AND COALESCE(claimed_at, created_at) < ?",
        (session_id, old),
    )
    for row in rows:
        await _fail_stuck(db, row["id"], old)


async def _fail_stuck(db: Database, print_id: str, old: str) -> None:
    await db.execute(
        "UPDATE prints SET state = 'failed', finished_at = ?, "
        "problem = CASE WHEN next_chunk = 0 THEN ? ELSE ? END WHERE id = ? "
        "AND state IN ('sending', 'printing') AND json_array_length(lm_jobs) < MAX(next_chunk, 1) "
        "AND COALESCE(claimed_at, created_at) < ?",
        (utcnow(), NOT_STARTED, MAYBE, print_id, old),
    )


async def print_labels(state, session_id: str, request_id: str, user: User) -> Print:
    """Start a print of the session's chosen labels. The same `request_id` is the same print."""
    db = state.db
    found = await db.fetchone(
        "SELECT id, session_id FROM prints WHERE request_id = ?", (request_id,)
    )
    if found is None:
        found = await _start(state, session_id, request_id, user)
    if found["session_id"] != session_id:
        raise BUSY
    return await _print(db, found["id"])  # type: ignore[return-value]


async def _start(state, session_id: str, request_id: str, user: User) -> Any:
    db = state.db
    tape = Tape.model_validate(state.settings.get().label_tape).model_dump()
    rows = [r for r in await session_labels(db, session_id) if r.picked and r.state == "ready"]
    chosen = await _printable(db, [r.id for r in rows])
    if not chosen:
        raise NOTHING
    if any(json.loads(r.definition or "{}").get("tape") != tape for r in chosen):
        raise STALE
    ordered = await print_order(db, chosen)
    await _release(db, session_id)
    pid = str(uuid4())
    try:
        await db.execute(
            "INSERT INTO prints (id, session_id, by_user, request_id, label_ids, definitions, "
            "state, created_at) VALUES (?, ?, ?, ?, ?, ?, 'sending', ?)",
            (
                pid,
                session_id,
                user.id,
                request_id,
                json.dumps([r.id for r in ordered]),
                json.dumps([json.loads(r.definition or "{}") for r in ordered]),
                utcnow(),
            ),
        )
    except sqlite3.IntegrityError:  # the unique indexes: the same press again, or a print running
        again = await db.fetchone(
            "SELECT id, session_id FROM prints WHERE request_id = ?", (request_id,)
        )
        if again is None:
            raise BUSY from None
        return again
    row = await db.fetchone("SELECT id, session_id FROM prints WHERE id = ?", (pid,))
    if await _claim(db, pid, 0):
        await _send(state, pid, 0)
    return row


async def _claim(db: Database, print_id: str, chunk: int) -> bool:
    row = await db.fetchone(
        "UPDATE prints SET next_chunk = ?, claimed_at = ? WHERE id = ? AND next_chunk = ? "
        "AND state IN ('sending', 'printing') RETURNING id",
        (chunk + 1, utcnow(), print_id, chunk),
    )
    return row is not None


async def _send(state, print_id: str, chunk: int) -> bool:
    """Send one claimed batch. False when it held nothing to print (everything in it is gone)."""
    db = state.db
    row = await db.fetchone("SELECT label_ids, definitions FROM prints WHERE id = ?", (print_id,))
    span = slice(chunk * MAX_LABELS, (chunk + 1) * MAX_LABELS)
    ids = json.loads(row["label_ids"])[span]
    stored = dict(zip(ids, json.loads(row["definitions"])[span], strict=True))
    rows = await _printable(db, ids)
    job = ""
    if rows:
        maker = _maker(state)
        if maker is None:
            await _fail(db, print_id, OFF)
            return True
        try:
            job = await maker.print([stored[r.id] for r in rows])
        except Rejected as exc:
            await _fail(db, print_id, exc.message)
            return True
        except LabelMakerError as exc:
            await _fail(db, print_id, MAYBE if exc.sent else UNREACHABLE)
            return True
    await db.execute(
        "UPDATE prints SET lm_jobs = json_insert(lm_jobs, '$[#]', ?), "
        "state = CASE WHEN state = 'sending' THEN 'printing' ELSE state END "
        "WHERE id = ? AND state IN ('sending', 'printing')",
        (job, print_id),
    )
    return bool(rows)


async def _mark(db: Database, row: Any, chunk: int) -> None:
    """The batch is printed: its labels say who printed them and when."""
    ids = json.loads(row["label_ids"])[chunk * MAX_LABELS : (chunk + 1) * MAX_LABELS]
    rows = await _printable(db, ids)
    when = utcnow()
    for label in rows:
        await db.execute(
            "UPDATE labels SET printed_by = ?, printed_at = ? WHERE id = ?",
            (row["by_user"], when, label.id),
        )
    done = json.loads(row["printed_ids"])
    done += [r.id for r in rows if r.id not in done]
    await db.execute(
        "UPDATE prints SET printed_ids = ? WHERE id = ? AND printed_ids = ?",
        (json.dumps(done), row["id"], row["printed_ids"]),
    )


async def refresh(state, print_id: str) -> Print:
    """Look at the batch being printed; when it is done, mark its labels and send the next one."""
    db = state.db
    while True:
        row = await db.fetchone("SELECT * FROM prints WHERE id = ?", (print_id,))
        if row is None or row["state"] not in LIVE:
            break
        jobs = json.loads(row["lm_jobs"])
        chunk = row["next_chunk"] - 1
        if chunk < 0 or len(jobs) <= chunk:
            old = (datetime.now(UTC) - timedelta(seconds=STUCK_S)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            await _fail_stuck(db, print_id, old)
            break  # being sent by whoever claimed it
        if jobs[chunk]:
            maker = _maker(state)
            if maker is None:
                await _fail(db, print_id, OFF)
                break
            try:
                status = await maker.job(jobs[chunk])
            except LabelMakerError:
                await _fail(db, print_id, LOST)
                break
            if status in ("queued", "printing"):
                break
            if status != "done":
                await _fail(db, print_id, FAILED)
                break
        await _mark(db, row, chunk)
        if row["next_chunk"] * MAX_LABELS >= len(json.loads(row["label_ids"])):
            await db.execute(
                "UPDATE prints SET state = 'done', finished_at = ? "
                "WHERE id = ? AND state IN ('sending', 'printing')",
                (utcnow(), print_id),
            )
            break
        if not await _claim(db, print_id, row["next_chunk"]):
            break
        if await _send(state, print_id, row["next_chunk"]):
            break  # sent: give it time
    return await _print(db, print_id)  # type: ignore[return-value]


class PrintMover:
    """Carries on the prints that are running, so a long one does not wait for the page to poll."""

    def __init__(self, state, *, every_s: float = 5.0) -> None:
        self._state = state
        self._every_s = every_s
        self._loop: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        task, self._loop = self._loop, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _forever(self) -> None:
        while True:
            await asyncio.sleep(self._every_s)
            try:
                await self.tick()
            except Exception:
                log.exception("moving prints on failed; it will try again")

    async def tick(self) -> None:
        marks = ",".join("?" * len(LIVE))
        rows = await self._state.db.fetchall(
            f"SELECT id FROM prints WHERE state IN ({marks}) ORDER BY created_at", LIVE
        )
        for row in rows:
            try:
                await refresh(self._state, row["id"])
            except Exception:
                log.exception("could not move a print on")
