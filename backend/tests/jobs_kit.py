"""A world for the worker's tests: a database with one person, one session, groups and photos, a
fake AI that can be held, and a clock that only moves when a test moves it."""

import asyncio
import io
import json
import types
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image

from whatsit.ai.client import Ai
from whatsit.ai.types import Reply
from whatsit.db import Database
from whatsit.jobs import Jobs
from whatsit.settings import SettingsValues
from whatsit.spending import Spending, stamp
from whatsit.users import LOCAL_ISSUER, upsert_user

SESSION = "00000000-0000-0000-0000-00000000a001"
START = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
HANG = object()


def jpeg(w=400, h=300) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "gray").save(out, "JPEG")
    return out.getvalue()


def found(**over) -> dict:
    base = dict(
        name="Hammer", description="Steel head.", manufacturer="", model_number="",
        serial_number="", size="", size_source="none", size_text="", needs_size=False,
        quantity=1, assortment=False, tags=[], new_tags=[], notes="", sure=True, photo=1,
        box=[40, 30, 200, 150],
    )  # fmt: skip
    return {**base, **over}


class Clock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def stamp(self, ago: float = 0) -> str:
        return stamp(self.now - timedelta(seconds=ago))


class Fake:
    """The AI. Each call takes the next step of the plan (the last repeats): a list of found
    items, an exception to raise, or HANG. `hold` makes every call wait first."""

    name, model, timeout_s, box_style = "anthropic", "claude-opus-5-5", 5.0, "pixels"

    def __init__(self, *plan, at_once=3, announce=None) -> None:
        self.plan = list(plan) or [[found()]]
        self.at_once = at_once
        self.announce = announce
        self.calls = self.active = self.peak = 0
        self.images: list[int] = []
        self.prompts: list = []  # (system, user) of each call
        self.schemas: list = []
        self.hold: asyncio.Event | None = None
        self.clock = None  # when set, each call's time is noted
        self.times: list = []
        self.arrived = asyncio.Condition()

    def fit(self, w, h):
        return w, h

    def image_tokens(self, w, h):
        return 100

    async def call(self, prompt, images, schema, max_output):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.images.append(len(images))
        self.prompts.append((prompt.system, prompt.user))
        self.schemas.append(schema)
        if self.clock is not None:
            self.times.append(self.clock())
        async with self.arrived:
            self.arrived.notify_all()
        if self.announce:
            print(self.announce, flush=True)
        try:
            if self.hold is not None:
                await self.hold.wait()
            step = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
            if step is HANG:
                await asyncio.Event().wait()
            if isinstance(step, BaseException):
                raise step
            return Reply(json.dumps(step if isinstance(step, dict) else {"items": step}), 100, 20)
        finally:
            self.active -= 1

    async def until(self, active: int) -> None:
        """Wait (for real, but only until it happens) for this many calls to be inside."""
        async with asyncio.timeout(10):
            async with self.arrived:
                await self.arrived.wait_for(lambda: self.active >= active)


class Config:
    def __init__(self, **kw) -> None:
        self.values = SettingsValues(
            ai_provider="anthropic", ai_model="claude-opus-5-5", anthropic_key="k1",
            ai_send_tags=False, **kw,
        )  # fmt: skip

    def get(self):
        return self.values

    def change(self, **kw) -> None:
        self.values = replace(self.values, **kw)


class Pictures:
    def __init__(self) -> None:
        self.missing: set[str] = set()
        self.data = jpeg()

    async def read_picture(self, row, kind):
        return None if row.id in self.missing else self.data


class World:
    def __init__(self, db: Database, clock: Clock, provider, cfg: Config, user) -> None:
        self.db, self.clock, self.provider, self.cfg, self.user = db, clock, provider, cfg, user
        self.pictures = Pictures()
        self.spending = Spending(db, cfg, clock=clock)
        self.ai = Ai(self.spending, cfg, provider_for=lambda values: self.provider)
        self.state = types.SimpleNamespace(
            db=db, settings=cfg, ai=self.ai, photos=self.pictures, memberships=None
        )
        self.jobs = Jobs(self.state, clock=clock, rng=lambda: 0.5)
        self.seq = 0

    @classmethod
    async def open(cls, path: Path, provider=None, *, clock=None, seed=True, **cfg):
        db = await Database.open(path)
        user = await upsert_user(db, LOCAL_ISSUER, "u1", "Alex", None, False)
        clock = clock or Clock()
        world = cls(db, clock, provider or Fake(), Config(**cfg), user)
        if seed:
            await db.execute(
                "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at) "
                "VALUES (?, 'c1', 'Home', ?, ?)",
                (SESSION, user.id, clock.stamp()),
            )
        return world

    def another_jobs(self, provider) -> Jobs:
        """A fresh worker on the same data, as after a restart."""
        self.provider = provider
        self.jobs = Jobs(self.state, clock=self.clock, rng=lambda: 0.5)
        return self.jobs

    async def group(self, *, days_old: float = 0) -> str:
        self.seq += 1
        gid = f"g{self.seq}"
        await self.db.execute(
            "INSERT INTO photo_groups (id, session_id, place_id, place_path, created_at) "
            "VALUES (?, ?, NULL, '[]', ?)",
            (gid, SESSION, self.clock.stamp(days_old * 86400)),
        )
        return gid

    async def photo(self, gid: str, *, state="ready") -> str:
        self.seq += 1
        pid = f"p{self.seq}"
        await self.db.execute(
            "INSERT INTO photos (id, session_id, group_id, sha256, bytes, width, height, state, "
            "seq, taken_at, uploaded_at, uploaded_by) "
            "VALUES (?, ?, ?, ?, 10, 400, 300, ?, ?, ?, ?, ?)",
            (pid, SESSION, gid, f"sha-{pid}", state, self.seq, self.clock.stamp(),
             self.clock.stamp(), self.user.id),
        )  # fmt: skip
        return pid

    async def shot(self, *, photos=1, days_old: float = 0) -> str:
        """A group with ready photos, already told to the worker."""
        gid = await self.group(days_old=days_old)
        for _ in range(photos):
            await self.photo(gid)
        await self.jobs.touch(gid)
        return gid

    async def delete(self, pid: str) -> None:
        await self.db.execute(
            "UPDATE photos SET deleted_at = ? WHERE id = ?", (self.clock.stamp(), pid)
        )

    async def restore(self, pid: str) -> None:
        await self.db.execute("UPDATE photos SET deleted_at = NULL WHERE id = ?", (pid,))

    async def states(self, gid: str) -> list[str]:
        rows = await self.db.fetchall(
            "SELECT state FROM jobs WHERE group_id = ? ORDER BY created_at, rowid", (gid,)
        )
        return [r["state"] for r in rows]

    async def job(self, gid: str, state: str | None = None):
        sql, args = "SELECT * FROM jobs WHERE group_id = ?", [gid]
        if state:
            sql, args = sql + " AND state = ?", [*args, state]
        return await self.db.fetchone(sql + " ORDER BY created_at DESC, rowid DESC", tuple(args))

    async def drafts(self, gid: str | None = None):
        from whatsit.drafts import drafts_view
        from whatsit.sessions import find_session

        view = await drafts_view(self.db, self.jobs, await find_session(self.db, SESSION))
        if gid is None:
            return view
        return view.groups[gid], [d for d in view.drafts if d.group_id == gid]

    async def usage(self) -> list[str]:
        rows = await self.db.fetchall("SELECT state FROM ai_usage ORDER BY id")
        return [r["state"] for r in rows]

    async def run_after(self, gid: str) -> str:
        return (await self.job(gid, "queued"))["run_after"]

    async def close(self) -> None:
        await self.jobs.stop()
        await self.db.close()
