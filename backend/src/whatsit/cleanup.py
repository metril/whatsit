"""Deleting photo files once Homebox has had its copies for long enough.

A session is saved when every group is read, every item is saved or skipped, and at least one is
saved. Its date is the latest of its items' `saved_at` and its photos' `uploaded_at`, worked out
at each sweep and never stored: a photo added later restarts the count. A photo the person
removed goes the same number of days after it was removed. Sessions that were never saved are
never cleaned.

An undo claims its draft (`undoing_at`) before it deletes in Homebox. A sweep never purges the
photos of a group whose draft is claimed, and the purge checks that in the same statement that
marks the photo, so a clean-up cannot slip in between the claim and the delete.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from whatsit.chat.schema import KEEP_DAYS as CHAT_KEEP_DAYS
from whatsit.drafts import drafts_view
from whatsit.sessions import find_photo, find_session
from whatsit.spending import stamp, utc_now
from whatsit.tidy.schema import KEEP_DAYS

log = logging.getLogger(__name__)

EVERY_S = 3600.0
OPEN_DRAFT = "('ready', 'approved', 'saving', 'save_failed')"
GUARD = (
    "AND NOT EXISTS (SELECT 1 FROM drafts d WHERE d.group_id = photos.group_id "
    f"AND (d.undoing_at IS NOT NULL OR (photos.deleted_at IS NULL AND d.state IN {OPEN_DRAFT})))"
)


class Cleaner:
    def __init__(self, state, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._state = state  # db, settings, jobs, photos
        self._db = state.db
        self._clock = clock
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
            try:
                await self.sweep()
            except Exception:
                log.exception("photo clean-up failed; it will try again")
            await asyncio.sleep(EVERY_S)

    async def sweep(self) -> int:
        """Delete what is due. Returns how many photos were removed."""
        cutoff = stamp(self._clock() - timedelta(days=self._state.settings.get().photo_keep_days))
        try:
            await self._state.photos.finish_purges()  # what an interrupted purge left behind
        except OSError:
            log.warning("could not delete some removed photos' files; trying again later")
        await self._db.execute(  # their items go with them (ON DELETE CASCADE)
            "DELETE FROM tidies WHERE touched_at < ?",
            (stamp(self._clock() - timedelta(days=KEEP_DAYS)),),
        )
        await self._db.execute(  # their messages go with them (ON DELETE CASCADE)
            "DELETE FROM chats WHERE touched_at < ?",
            (stamp(self._clock() - timedelta(days=CHAT_KEEP_DAYS)),),
        )
        removed = 0
        for row in await self._db.fetchall(
            "SELECT DISTINCT session_id FROM photos WHERE purged_at IS NULL"
        ):
            removed += await self._session(row["session_id"], cutoff)
        return removed

    async def _session(self, session_id: str, cutoff: str) -> int:
        photos = await self._db.fetchall(
            "SELECT id, uploaded_at, deleted_at FROM photos WHERE session_id = ? "
            "AND purged_at IS NULL",
            (session_id,),
        )
        due: list[str] = []
        for p in photos:
            if p["deleted_at"] is not None and p["deleted_at"] < cutoff:
                due.append(p["id"])
        if due:  # a removed photo whose item is still waiting to be saved stays
            held = {
                r["photo_id"]
                for r in await self._db.fetchall(
                    f"SELECT photo_id FROM drafts WHERE session_id = ? AND state IN {OPEN_DRAFT}",
                    (session_id,),
                )
            }
            due = [pid for pid in due if pid not in held]
        if await self._saved_before(session_id, cutoff):
            due += [p["id"] for p in photos if p["deleted_at"] is None]
        found = [await find_photo(self._db, pid) for pid in dict.fromkeys(due)]
        gone = [p for p in found if p is not None and p.purged_at is None]
        if gone:
            return await self._state.photos.purge(gone, guard=GUARD)
        return 0

    async def _saved_before(self, session_id: str, cutoff: str) -> bool:
        session = await find_session(self._db, session_id)
        if session is None:
            return False
        # Whatever the view shows or hides: an item still to be saved keeps every photo.
        unsaved = await self._db.fetchone(
            f"SELECT 1 FROM drafts WHERE session_id = ? AND state IN {OPEN_DRAFT}", (session_id,)
        )
        if unsaved is not None:
            return False
        view = await drafts_view(self._db, self._state.jobs, session)
        states = [d.state for d in view.drafts]
        if (
            not view.groups
            or any(g.state != "done" for g in view.groups.values())
            or "saved" not in states
            or any(s not in ("saved", "skipped") for s in states)
        ):
            return False
        row = await self._db.fetchone(
            "SELECT MAX(saved_at) AS saved FROM drafts WHERE session_id = ? AND state = 'saved'",
            (session_id,),
        )
        uploaded = await self._db.fetchone(
            "SELECT MAX(uploaded_at) AS up FROM photos WHERE session_id = ?", (session_id,)
        )
        latest = max(row["saved"] or "", uploaded["up"] or "")
        return latest < cutoff
