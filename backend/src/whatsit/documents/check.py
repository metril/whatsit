"""The background check: every 15 minutes, each person's own Paperless token looks for documents
with the tags or types they chose. Reads only; matching (later) never writes to Homebox either.

The cursor moves to the newest `modified` actually read, in the same transaction that queues
those documents, so nothing is lost between the two. A read that fails moves nothing."""

import asyncio
import json
import logging
import random
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from whatsit.db import utcnow
from whatsit.documents.choices import FIRST_LOOK_DAYS
from whatsit.documents.match import AI_PAUSED, AI_WAITS, PERSON_WAITS, match_receipt
from whatsit.errors import ApiError
from whatsit.paperless_client import (
    REFUSED,
    PaperDoc,
    Paperless,
    PaperlessError,
    PaperlessRefused,
)
from whatsit.schemas import User

log = logging.getLogger(__name__)

PERIOD_S = 900.0
MATCH_PER_ROUND = 50
JITTER_S = 60.0
_ON = "(tag_ids != '[]' OR type_ids != '[]') AND collection_id IS NOT NULL"


class DocumentChecker:
    def __init__(self, state: Any, *, period_s: float = PERIOD_S) -> None:
        self._state = state
        self._db = state.db
        self._period = period_s
        self._wake_event = asyncio.Event()
        self._loop: asyncio.Task[None] | None = None
        self._all = True  # the first round, and any wake, looks at everyone
        self._asked: set[int] = set()  # "Check now" from these people
        self._serving: set[int] = set()  # the people in the round that is running
        self._busy: dict[int, asyncio.Lock] = {}
        self._next = 0.0

    # -- lifecycle ----------------------------------------------------------------------------

    async def start(self) -> None:
        await self._db.execute("UPDATE receipts SET state = 'queued' WHERE state = 'matching'")
        self._loop = asyncio.create_task(self._forever())

    async def stop(self) -> None:
        task, self._loop = self._loop, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def wake(self) -> None:
        """A person reconnected, or something changed: everyone is looked at now."""
        self._all = True
        self._wake_event.set()

    async def drain(self) -> None:
        """For tests: one round over everyone, now."""
        await self._round(True)

    def checking(self, user_id: int) -> bool:
        lock = self._busy.get(user_id)
        busy = lock is not None and lock.locked()
        return user_id in self._asked or user_id in self._serving or busy

    # -- asking -------------------------------------------------------------------------------

    async def check_now(self, user: User) -> None:
        row = await self._db.fetchone(
            f"SELECT problem FROM document_choices WHERE user_id = ? AND {_ON}", (user.id,)
        )
        if row is None:
            raise ApiError(409, "matching_off", "Choose Paperless tags or types first.")
        if row["problem"] is not None:
            raise ApiError(409, "needs_reconnect", REFUSED)
        self._asked.add(user.id)
        self._wake_event.set()

    # -- the loop -----------------------------------------------------------------------------

    async def _forever(self) -> None:
        while True:
            self._wake_event.clear()
            everyone = self._all or time.monotonic() >= self._next
            if everyone:
                self._all = False
                self._next = time.monotonic() + self._period + random.uniform(-JITTER_S, JITTER_S)
            try:
                await self._round(everyone)
            except Exception:
                log.exception("The document check could not run")
            wait = max(0.05, self._next - time.monotonic())
            try:
                await asyncio.wait_for(self._wake_event.wait(), wait)
            except TimeoutError:
                pass

    async def _round(self, everyone: bool) -> None:
        # No await between leaving `_asked` and entering `_serving`: `checking` never blinks off.
        asked, self._asked = self._asked, set()
        self._serving.update(asked)
        people: list[int] = []
        try:
            rows = await self._db.fetchall(
                "SELECT user_id FROM document_choices "
                f"WHERE {_ON} AND problem IS NULL ORDER BY user_id"
            )
            people = [r["user_id"] for r in rows if everyone or r["user_id"] in asked]
            self._serving.update(people)
            for user_id in people:
                try:
                    await self.check_person(user_id)
                except Exception:
                    log.exception("The document check for one person failed")
            await self._resume()  # a save waiting on Homebox goes first
            await self._match()
        finally:
            self._serving.difference_update(people, asked)

    async def _resume(self) -> None:
        """Receipts that were approved and are still saving (Homebox was away, or the app
        restarted) go on from where they stopped. The saver is `state.save_receipt`, set by the app,
        so that matching imports nothing from saving."""
        rows = await self._db.fetchall(
            "SELECT id FROM receipts WHERE state = 'saving' ORDER BY rowid"
        )
        for row in rows:
            try:
                await self._state.save_receipt(self._state, row["id"])
            except Exception:
                log.exception("One receipt could not be saved")

    async def _match(self) -> None:
        """The oldest queued documents, at most 50 a round. Pausing AI pauses only this: the
        documents stay queued and the next round tries again."""
        rows = await self._db.fetchall(
            "SELECT id, user_id FROM ("
            "SELECT r.id, r.user_id, r.created_at, r.rowid AS rid, "
            "ROW_NUMBER() OVER (PARTITION BY r.user_id ORDER BY r.created_at, r.rowid) AS turn "
            "FROM receipts r JOIN document_choices c ON c.user_id = r.user_id "
            "WHERE r.state = 'queued' AND c.problem IS NULL AND c.collection_id IS NOT NULL "
            "AND (c.tag_ids != '[]' OR c.type_ids != '[]')) "
            "ORDER BY turn, created_at, rid LIMIT ?",  # one each in turn, so nobody is crowded out
            (MATCH_PER_ROUND,),
        )
        newest: dict[tuple[int, str], list[dict]] = {}
        skipped: set[int] = set()
        for row in rows:
            if row["user_id"] in skipped:
                continue
            if self._state.jobs.gate() is not None:
                return
            try:
                outcome = await match_receipt(self._state, row["id"], newest=newest)
            except Exception:
                log.exception("One document could not be matched")
                continue
            if outcome == PERSON_WAITS:
                skipped.add(row["user_id"])
            elif outcome in (AI_PAUSED, AI_WAITS):
                return

    # -- one person ---------------------------------------------------------------------------

    async def check_person(self, user_id: int) -> int:
        """Queue the person's new documents. Returns how many receipts are new."""
        async with self._busy.setdefault(user_id, asyncio.Lock()):
            return await self._check(user_id)

    async def _check(self, user_id: int) -> int:
        row = await self._db.fetchone(
            "SELECT c.*, u.paperless_token AS token FROM document_choices c "
            "JOIN users u ON u.id = c.user_id WHERE c.user_id = ? AND c.problem IS NULL "
            "AND c.collection_id IS NOT NULL AND (c.tag_ids != '[]' OR c.type_ids != '[]') "
            "AND u.paperless_token IS NOT NULL",
            (user_id,),
        )
        url = self._state.settings.get().paperless_url
        if row is None or not url:
            return 0
        ciphertext = row["token"]
        client = Paperless(url, self._state.box.decrypt(ciphertext))
        cursor = row["cursor"] or (datetime.now(UTC) - timedelta(days=FIRST_LOOK_DAYS)).isoformat()
        try:
            docs = await client.changed(
                cursor, json.loads(row["tag_ids"]), json.loads(row["type_ids"])
            )
        except PaperlessRefused:
            await self._db.execute(
                "UPDATE document_choices SET problem = ? WHERE user_id = ? AND EXISTS "
                "(SELECT 1 FROM users WHERE id = ? AND paperless_token = ?)",
                (REFUSED, user_id, user_id, ciphertext),
            )
            return 0
        except PaperlessError as exc:
            log.warning("Paperless could not be read for one person: %s", exc)
            return 0  # the cursor stays; the next round tries again
        ids = [uuid.uuid4().hex for _ in docs]
        await self._db.execute_atomic(self._statements(row, ciphertext, cursor, docs, ids))
        return await self._made(ids)

    def _statements(
        self, row: Any, ciphertext: str, cursor: str, docs: list[PaperDoc], ids: list[str]
    ) -> list[tuple[str, tuple[Any, ...]]]:
        """Every write is only made while the choices and the token are still the ones that were
        read: a change in between (new choices, a new token, a disconnect) discards this read."""
        user_id, collection = row["user_id"], row["collection_id"]
        still = (
            "EXISTS (SELECT 1 FROM document_choices c JOIN users u ON u.id = c.user_id "
            "WHERE c.user_id = ? AND c.collection_id = ? AND c.cursor IS ? AND c.problem IS NULL "
            "AND u.paperless_token = ?)"
        )
        guard = (user_id, collection, row["cursor"], ciphertext)
        now = utcnow()
        statements: list[tuple[str, tuple[Any, ...]]] = [
            (
                "INSERT OR IGNORE INTO receipts (id, user_id, collection_id, doc_id, title, "
                "created, sender, state, created_at) SELECT ?, ?, ?, ?, ?, ?, ?, 'queued', ? "
                f"WHERE {still}",
                (
                    receipt_id,
                    user_id,
                    collection,
                    doc.id,
                    doc.title,
                    doc.created,
                    doc.correspondent,
                    now,
                    *guard,
                ),
            )
            for doc, receipt_id in zip(docs, ids, strict=True)
        ]
        newest = max((d.modified for d in docs), key=datetime.fromisoformat, default=None)
        moved = cursor if newest is None else _later(cursor, newest)
        statements.append(  # last: it changes what `still` looks at
            (
                "UPDATE document_choices SET cursor = ?, checked_at = ? WHERE user_id = ? "
                "AND collection_id = ? AND cursor IS ? AND problem IS NULL AND EXISTS "
                "(SELECT 1 FROM users WHERE id = ? AND paperless_token = ?)",
                (moved, now, user_id, collection, row["cursor"], user_id, ciphertext),
            )
        )
        return statements

    async def _made(self, ids: list[str]) -> int:
        """How many of the receipts just offered were really inserted (the others were known)."""
        made = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            row = await self._db.fetchone(
                f"SELECT COUNT(*) AS n FROM receipts WHERE id IN ({','.join('?' * len(chunk))})",
                tuple(chunk),
            )
            made += row["n"]
        return made


def _later(cursor: str, newest: str) -> str:
    return newest if datetime.fromisoformat(newest) > datetime.fromisoformat(cursor) else cursor
