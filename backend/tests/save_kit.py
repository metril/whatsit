"""A world for saving tests: a database, a fake Homebox, people with keys, and approved drafts.
The Saver is driven by hand (`drain`), with a clock that only moves when a test moves it."""

import json
import os
import types
from dataclasses import dataclass, field
from pathlib import Path

from fake_homebox import HB, FakeHomebox
from PIL import Image

from whatsit.db import Database, utcnow
from whatsit.dupes import Checker
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient
from whatsit.saving import Saver
from whatsit.users import LOCAL_ISSUER, upsert_user

SESSION = "00000000-0000-0000-0000-00000000a001"
START = 1_800_000_000.0
KEYS = {"Alex": "alex-key-0001", "Bea": "bea-key-0002"}


class Killed(BaseException):
    """The process died here. Not an Exception, so nothing in the Saver can catch it."""


class Clock:
    def __init__(self, now: float = START) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def noisy(side: int = 900) -> bytes:
    """A JPEG that stays big however it is shrunk (random pixels), made fresh every time."""
    import io

    im = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()


def plain(side: int = 400) -> bytes:
    import io

    out = io.BytesIO()
    Image.new("RGB", (side, side), (120, 90, 60)).save(out, "JPEG")
    return out.getvalue()


class Pictures:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.gone: set[str] = set()
        self.default = plain()

    async def read_picture(self, row, kind):
        assert kind == "view"
        return None if row.id in self.gone else self.data.get(row.id, self.default)


class Memberships:
    """Hands out clients with a person's key, like the real one, or turns the key down."""

    def __init__(self) -> None:
        self.keys: dict[int, str] = {}
        self.rejected: set[int] = set()
        self.asked: list[int] = []

    async def client(self, user, collection_id):
        self.asked.append(user.id)
        if user.id in self.rejected:
            raise ApiError(409, "homebox_reconnect", "reconnect")
        return HomeboxClient(HB, self.keys[user.id], collection_id)


@dataclass
class World:
    db: Database
    fake: FakeHomebox
    clock: Clock
    state: types.SimpleNamespace
    people: dict[str, int]
    cid: str
    place: dict
    pictures: Pictures
    savers: list[Saver] = field(default_factory=list)
    n: int = 0

    def saver(self) -> Saver:
        made = Saver(self.state, clock=self.clock)
        self.savers.append(made)
        return made

    async def seed(
        self, *, drafts: int = 1, photos: int = 1, by: str = "Alex", box=None, **value
    ) -> list[str]:
        """`drafts` groups, each with `photos` ready photos, and one approved draft per group."""
        made = []
        for _ in range(drafts):
            self.n += 1
            gid = f"g{self.n}"
            await self.db.execute(
                "INSERT INTO photo_groups (id, session_id, place_id, place_path, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (gid, SESSION, self.place["id"], json.dumps(["Shed", "Top"]), utcnow()),
            )
            first = None
            for k in range(photos):
                pid = f"p{self.n}-{k}"
                first = first or pid
                await self.db.execute(
                    "INSERT INTO photos (id, session_id, group_id, sha256, bytes, width, height, "
                    "state, seq, taken_at, uploaded_at, uploaded_by) "
                    "VALUES (?, ?, ?, 'x', 10, 400, 400, 'ready', ?, ?, ?, ?)",
                    (pid, SESSION, gid, k, f"2026-12-12T10:00:0{k}Z", utcnow(), self.people[by]),
                )
            body = {
                "name": "Hammer", "description": "Steel head.", "manufacturer": "Acme",
                "model_number": "H-1", "serial_number": "SN-7", "size": "", "notes": "Loose",
                "quantity": 2, "tags": [], **value,
            }  # fmt: skip
            did = f"d{self.n}"
            await self.db.execute(
                "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, value, "
                "photo_id, box, checks, state, approved_by, approved_at, touched_at, created_at) "
                "VALUES (?, ?, ?, NULL, 0, NULL, ?, ?, ?, '[]', 'approved', ?, ?, ?, ?)",
                (did, SESSION, gid, json.dumps(body), first,
                 None if box is None else json.dumps(box),
                 self.people[by], utcnow(), utcnow(), utcnow()),
            )  # fmt: skip
            made.append(did)
        return made

    def items(self) -> list[dict]:
        return list(self.fake.items.get(self.cid, {}).values())

    async def draft(self, did: str):
        return await self.db.fetchone("SELECT * FROM drafts WHERE id = ?", (did,))

    async def steps(self, did: str) -> dict[str, str]:
        rows = await self.db.fetchall(
            "SELECT step, outcome FROM save_steps WHERE draft_id = ?", (did,)
        )
        return {r["step"]: r["outcome"] for r in rows}

    async def close(self) -> None:
        for saver in self.savers:
            await saver.stop()
        await self.db.close()


async def open_world(mock, path: Path, *, state_file: Path | None = None, load=False) -> World:
    """A world in `path`. With `load`, the fake Homebox and the database are what a killed process
    left (the people and keys are rebuilt the same way)."""
    db = await Database.open(path / "save.db")
    fake = FakeHomebox(mock, state_file)
    mem = Memberships()
    people = {}
    for name in KEYS:
        user = await upsert_user(db, LOCAL_ISSUER, name.lower(), name, None, False)
        people[name] = user.id
        mem.keys[user.id] = KEYS[name]
    if load:
        fake.load_state(state_file)
        cid = next(iter(fake.trees))
        place = fake.trees[cid][0]["children"][0]
    else:
        cid = fake.collection(KEYS["Alex"], "Home", tree=[fake.place("Shed", [fake.place("Top")])])
        fake.keys[KEYS["Bea"]] = list(fake.keys[KEYS["Alex"]])
        place = fake.trees[cid][0]["children"][0]
        await db.execute(
            "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at) "
            "VALUES (?, ?, 'Home', ?, ?)",
            (SESSION, cid, people["Alex"], utcnow()),
        )
        fake._save()
    state = types.SimpleNamespace(db=db, memberships=mem, photos=Pictures())
    clock = Clock()
    state.checker = Checker(state, clock=clock)
    return World(db, fake, clock, state, people, cid, place, state.photos)
