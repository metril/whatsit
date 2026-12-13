import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from whatsit.db import Database
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxNotFound, HomeboxUnauthorized, HomeboxUnavailable
from whatsit.recognise.tags import tags_for
from whatsit.schemas import Tag, User
from whatsit.settings import SettingsValues

USER = User(id=1, name="u", email=None, is_admin=False)
CID = "11111111-2222-3333-4444-555555555555"
T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


class Clock:
    now = T0

    def __call__(self):
        return self.now


class Client:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    async def tags(self):
        self.calls += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        if callable(self.answer):
            return await self.answer()
        return self.answer


class Members:
    def __init__(self, client, member=True):
        self.c, self.member, self.required = client, member, 0

    async def require(self, user, cid):
        self.required += 1
        if not self.member:
            raise ApiError(404, "not_found", "Not found")

    async def client(self, user, cid):
        return self.c


@pytest.fixture
async def rig(tmp_path):
    db = await Database.open(tmp_path / "t.db")
    settings = SimpleNamespace(values=SettingsValues(ai_send_tags=True))
    settings.get = lambda: settings.values
    clock = Clock()

    def state(client, member=True):
        return SimpleNamespace(db=db, settings=settings, memberships=Members(client, member))

    async def ask(app, **kw):
        return await tags_for(app, USER, CID, clock=clock, **kw)

    yield SimpleNamespace(db=db, settings=settings, clock=clock, state=state, ask=ask)
    await db.close()


A, B = Tag(id="a", name="Alpha"), Tag(id="b", name="Beta")


async def test_fresh_saved_tags_are_used_without_asking(rig):
    client = Client([B, A])
    app = rig.state(client)
    assert await rig.ask(app) == [A, B]  # by name
    rig.clock.now = T0 + timedelta(minutes=9)
    assert await rig.ask(app) == [A, B] and client.calls == 1
    rig.clock.now = T0 + timedelta(minutes=11)
    client.answer = [A]
    assert await rig.ask(app) == [A] and client.calls == 2


async def test_expired_key_uses_saved_tags(rig):
    client = Client([A])
    app = rig.state(client)
    await rig.ask(app)
    rig.clock.now = T0 + timedelta(hours=1)
    client.answer = HomeboxUnauthorized("x")
    assert await rig.ask(app) == [A]
    client.answer = HomeboxUnavailable("down")
    assert await rig.ask(app) == [A]


async def test_nothing_saved_and_homebox_down_gives_none(rig):
    assert await rig.ask(rig.state(Client(HomeboxUnavailable("down")))) is None


async def test_missing_endpoint_means_no_tags(rig):
    app = rig.state(Client([A]))
    await rig.ask(app)
    rig.clock.now = T0 + timedelta(hours=1)
    app.memberships.c.answer = HomeboxNotFound("x")
    assert await rig.ask(app) == []


async def test_left_collection_sends_no_tags(rig):
    app = rig.state(Client([A]))
    await rig.ask(app)
    gone = rig.state(Client([A]), member=False)
    assert await rig.ask(gone) is None and gone.memberships.c.calls == 0


async def test_saved_tags_need_the_membership_check_to_pass(rig):
    app = rig.state(Client([A]))
    await rig.ask(app)

    async def trouble(user, cid):
        raise ApiError(503, "unavailable", "down")

    app.memberships.require = trouble
    assert await rig.ask(app) is None


async def test_switched_off_asks_nobody(rig):
    rig.settings.values = SettingsValues(ai_send_tags=False)
    app = rig.state(Client([A]))
    assert await rig.ask(app) is None and app.memberships.required == 0


async def test_first_200_by_name(rig):
    many = [Tag(id=f"i{n}", name=f"T{n:03}") for n in range(250)][::-1]
    got = await rig.ask(rig.state(Client(many)))
    assert len(got) == 200 and got[0].name == "T000" and got[-1].name == "T199"


async def test_slow_homebox_does_not_hold_up_reading(rig):
    async def never():
        await asyncio.Event().wait()

    got = await asyncio.wait_for(rig.ask(rig.state(Client(never)), timeout=0.01), 5)
    assert got is None


async def test_new_homebox_address_forgets_tags(rig, tmp_path):
    from whatsit.secretbox import SecretBox
    from whatsit.settings import SettingsStore

    store = await SettingsStore.load(rig.db, SecretBox.open(tmp_path, has_secrets=False))
    await store.update({"homebox_url": "https://hb.example.com"})
    await rig.ask(rig.state(Client([A])))
    assert await rig.db.fetchone("SELECT 1 FROM collection_tags")
    await store.update({"homebox_url": "https://other.example.com"})
    assert await rig.db.fetchone("SELECT 1 FROM collection_tags") is None
