import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from conftest import login_as, new_client, session_cookie, set_oidc_active
from fake_homebox import HB, FakeHomebox
from fake_paperless import PL, FakePaperless

from whatsit import session
from whatsit.paperless_client import REFUSED
from whatsit.users import upsert_user

ALEX = "pl-alex-token-1"
SAM = "pl-sam-token-2"


def ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


@pytest.fixture
async def two(make_client):
    app, c = await make_client()
    await app.state.settings.update({"homebox_url": HB, "paperless_url": PL})
    await set_oidc_active(app)
    alex = await login_as(c, admin=False)
    issuer = app.state.settings.get().oidc_issuer
    sam = await upsert_user(app.state.db, issuer, "sam-sub", "sam", None, False)
    c2 = new_client(app)
    c2.cookies.set(session.COOKIE, session_cookie(app, sam.id))
    with respx.mock(assert_all_called=False) as mock:
        homebox = FakeHomebox(mock)
        fake = FakePaperless(mock)
        fake.user(ALEX, "alex")
        fake.user(SAM, "sam")
        fake.tag_names = {1: "receipt", 2: "manual"}
        fake.type_names = {7: "Invoice"}
        home = homebox.collection("alex-key", "Home")
        shed = homebox.collection("sam-key", "Shed")
        for client, key, token in ((c, "alex-key", ALEX), (c2, "sam-key", SAM)):
            assert (await client.put("/api/v1/me/connections/homebox", json={"token": key})).json()[
                "ok"
            ]
            r = await client.put("/api/v1/me/connections/paperless", json={"token": token})
            assert r.json()["ok"], r.text
        yield app, (c, alex, home), (c2, sam, shed), fake
    await c2.aclose()


def pick(collection, tags=(1,), types=()):
    return {"collection_id": collection, "tag_ids": list(tags), "type_ids": list(types)}


async def choose(person, **kw):
    client, _, collection = person
    r = await client.put("/api/v1/documents/choices", json=pick(collection, **kw))
    assert r.status_code == 200, r.text


async def receipts(app, user):
    rows = await app.state.db.fetchall(
        "SELECT doc_id, state, title, created, sender FROM receipts WHERE user_id = ? "
        "ORDER BY doc_id",
        (user.id,),
    )
    return [dict(r) for r in rows]


async def choices_row(app, user):
    return await app.state.db.fetchone(
        "SELECT * FROM document_choices WHERE user_id = ?", (user.id,)
    )


def used(fake, token) -> list[str]:
    return [
        r.url.path
        for r in fake.requests
        if r.headers.get("authorization") == f"Token {token}" and "/documents/" in r.url.path
    ]


async def test_finds_new_documents_per_person_with_own_token(two):
    app, alex, sam, fake = two
    fake.correspondent_names = {5: "Acme Ltd"}
    fake.doc(1, ago(5), tags=[1], owner="alex", correspondent=5)
    fake.doc(2, ago(4), tags=[1], owner="sam")
    fake.doc(3, ago(3), tags=[2], owner="alex")  # not a chosen tag
    await choose(alex)
    await choose(sam)
    await app.state.documents.drain()
    got = await receipts(app, alex[1])
    assert [(r["doc_id"], r["state"], r["sender"]) for r in got] == [(1, "queued", "Acme Ltd")]
    assert got[0]["title"] == "Document 1" and got[0]["created"] == "2026-01-05"
    assert [r["doc_id"] for r in await receipts(app, sam[1])] == [2]
    assert used(fake, ALEX) and used(fake, SAM)


async def test_nothing_fetched_when_matching_off(two):
    app, alex, sam, fake = two
    fake.doc(1, ago(5), tags=[1])
    await choose(alex, tags=(), types=())  # saved with nothing chosen
    await app.state.documents.drain()
    assert await app.state.documents.check_person(alex[1].id) == 0
    assert await app.state.documents.check_person(sam[1].id) == 0  # no choices at all
    assert [r for r in fake.requests if "/documents/" in r.url.path] == []
    assert await receipts(app, alex[1]) == []


async def test_cursor_moves_to_newest_modified(two):
    app, alex, _, fake = two
    newest = ago(2)
    fake.doc(1, ago(5), tags=[1])
    fake.doc(3, newest, tags=[1])
    fake.doc(2, ago(3), tags=[1])
    await choose(alex)
    assert await app.state.documents.check_person(alex[1].id) == 3
    row = await choices_row(app, alex[1])
    assert row["cursor"] == newest and row["checked_at"] and row["problem"] is None
    fake.doc(4, ago(1), tags=[1])
    assert await app.state.documents.check_person(alex[1].id) == 1
    assert (await choices_row(app, alex[1]))["cursor"] == fake.docs[-1]["modified"]


async def test_same_document_never_queued_twice(two):
    app, alex, _, fake = two
    doc = fake.doc(1, ago(5), tags=[1])
    await choose(alex)
    assert await app.state.documents.check_person(alex[1].id) == 1
    doc["modified"] = ago(1)  # edited later: it is listed again
    assert await app.state.documents.check_person(alex[1].id) == 0
    assert len(await receipts(app, alex[1])) == 1
    assert (await choices_row(app, alex[1]))["cursor"] == doc["modified"]


async def test_dismissed_never_returns(two):
    app, alex, _, fake = two
    doc = fake.doc(1, ago(5), tags=[1])
    await choose(alex)
    await app.state.documents.check_person(alex[1].id)
    await app.state.db.execute("UPDATE receipts SET state = 'dismissed'")
    doc["modified"] = ago(1)
    await app.state.documents.check_person(alex[1].id)
    assert [r["state"] for r in await receipts(app, alex[1])] == ["dismissed"]


async def test_revoked_token_stops_only_that_person(two):
    app, alex, sam, fake = two
    fake.doc(1, ago(5), tags=[1], owner="alex")
    fake.doc(2, ago(5), tags=[1], owner="sam")
    await choose(alex)
    await choose(sam)
    before = (await choices_row(app, alex[1]))["cursor"]
    del fake.users[ALEX]  # Paperless ended the token
    await app.state.documents.drain()
    row = await choices_row(app, alex[1])
    assert row["problem"] == REFUSED and row["cursor"] == before
    assert await receipts(app, alex[1]) == []
    assert [r["doc_id"] for r in await receipts(app, sam[1])] == [2]
    conn = (await alex[0].get("/api/v1/me/connections")).json()["paperless"]
    assert conn["connected"] is True and conn["needs_reconnect"] is True
    assert (await sam[0].get("/api/v1/me/connections")).json()["paperless"][
        "needs_reconnect"
    ] is False
    fake.requests.clear()
    await app.state.documents.drain()
    assert used(fake, ALEX) == []  # skipped until they reconnect


async def test_reconnect_wakes_the_check(two):
    app, alex, _, fake = two
    fake.doc(1, ago(5), tags=[1], owner="alex")
    await choose(alex)
    del fake.users[ALEX]
    await app.state.documents.drain()
    assert (await choices_row(app, alex[1]))["problem"] == REFUSED
    fake.user("pl-alex-new", "alex")
    r = await alex[0].put("/api/v1/me/connections/paperless", json={"token": "pl-alex-new"})
    assert r.json()["ok"] is True
    for _ in range(100):  # the background loop is woken; no drain here
        if await receipts(app, alex[1]):
            break
        await asyncio.sleep(0.05)
    assert [r["doc_id"] for r in await receipts(app, alex[1])] == [1]
    assert (await alex[0].get("/api/v1/me/connections")).json()["paperless"][
        "needs_reconnect"
    ] is False


async def test_unreachable_paperless_keeps_cursor(two):
    app, alex, _, fake = two
    fake.doc(1, ago(5), tags=[1])
    await choose(alex)
    before = await choices_row(app, alex[1])
    fake.forced = httpx.ConnectError("down")
    await app.state.documents.drain()
    row = await choices_row(app, alex[1])
    assert (row["cursor"], row["problem"], row["checked_at"]) == (before["cursor"], None, None)
    assert await receipts(app, alex[1]) == []
    fake.forced = None
    await app.state.documents.drain()  # the next round tries again
    assert len(await receipts(app, alex[1])) == 1


async def test_unsteady_read_moves_nothing(two):
    app, alex, _, fake = two
    fake.ignore_ordering = True
    fake.doc(1, ago(2), tags=[1])
    fake.doc(2, ago(5), tags=[1])  # stored out of order, so every try breaks the order check
    await choose(alex)
    before = (await choices_row(app, alex[1]))["cursor"]
    assert await app.state.documents.check_person(alex[1].id) == 0
    assert (await choices_row(app, alex[1]))["cursor"] == before
    assert await receipts(app, alex[1]) == []


async def test_choices_changed_during_a_read_drop_that_read(two):
    app, alex, _, fake = two
    fake.doc(1, ago(5), tags=[1])
    await choose(alex)

    def change():
        asyncio.get_running_loop().create_task(  # runs after the first page was answered
            app.state.db.execute(
                "UPDATE document_choices SET cursor = '2020-01-01T00:00:00+00:00' "
                "WHERE user_id = ?",
                (alex[1].id,),
            )
        )

    fake.after_first_page = change
    assert await app.state.documents.check_person(alex[1].id) == 0
    assert await receipts(app, alex[1]) == []
    assert (await choices_row(app, alex[1]))["cursor"] == "2020-01-01T00:00:00+00:00"


async def test_check_now_409_when_token_refused(two):
    app, alex, _, fake = two
    await choose(alex)
    del fake.users[ALEX]
    await app.state.documents.drain()
    r = await alex[0].post("/api/v1/documents/check", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "needs_reconnect"


async def test_check_now_409_when_off(two):
    app, alex, _, fake = two
    r = await alex[0].post("/api/v1/documents/check", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "matching_off"
    assert r.json()["error"]["message"] == "Choose Paperless tags or types first."
    fake.doc(1, ago(5), tags=[1])
    await choose(alex)
    r = await alex[0].post("/api/v1/documents/check", json={})
    assert r.status_code == 202 and r.json() == {"checking": True}
    for _ in range(100):
        if await receipts(app, alex[1]):
            break
        await asyncio.sleep(0.05)
    assert len(await receipts(app, alex[1])) == 1


async def test_checking_stays_true_between_leaving_asked_and_entering_the_round(two):
    app, alex, _sam, _fake = two
    await choose(alex)
    checker = app.state.documents
    await checker.stop()
    db, real = app.state.db, app.state.db.fetchall
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocked(sql, *args, **kw):
        if "FROM document_choices" in sql and "ORDER BY user_id" in sql:
            entered.set()
            await release.wait()
        return await real(sql, *args, **kw)

    db.fetchall = blocked
    await checker.check_now(alex[1])
    loop = asyncio.create_task(checker._forever())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert checker.checking(alex[1].id)  # the round has begun but has not read who is in it
    finally:
        release.set()
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        db.fetchall = real


async def test_checking_ends_when_reading_the_round_fails(two):
    app, alex, _sam, _fake = two
    await choose(alex)
    checker = app.state.documents
    await checker.stop()
    db, real = app.state.db, app.state.db.fetchall

    async def broken(sql, *args, **kw):
        if "FROM document_choices" in sql and "ORDER BY user_id" in sql:
            raise RuntimeError("db down")
        return await real(sql, *args, **kw)

    db.fetchall = broken
    await checker.check_now(alex[1])
    try:
        with pytest.raises(RuntimeError):
            await checker._round(False)
    finally:
        db.fetchall = real
    assert not checker.checking(alex[1].id)
