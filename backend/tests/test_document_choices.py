from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from conftest import login_as, set_oidc_active
from fake_homebox import HB, FakeHomebox
from fake_paperless import PL, FakePaperless

TOKEN = "pl-secret-token-1"
OTHER = "pl-secret-token-2"


@pytest.fixture
async def pl(make_client):
    app, c = await make_client()
    await app.state.settings.update({"homebox_url": HB, "paperless_url": PL})
    await set_oidc_active(app)
    user = await login_as(c, admin=False)
    with respx.mock(assert_all_called=False) as mock:
        homebox = FakeHomebox(mock)
        fake = FakePaperless(mock)
        fake.user(TOKEN, "alex")
        fake.user(OTHER, "sam")
        fake.tag_names = {1: "receipt", 2: "manual"}
        fake.type_names = {7: "Invoice"}
        collection = homebox.collection("alex-key", "Home")
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "alex-key"})
        assert r.json()["ok"] is True, r.text
        r = await c.put("/api/v1/me/connections/paperless", json={"token": TOKEN})
        assert r.json()["ok"] is True, r.text
        yield app, c, user, fake, collection


def body(collection, tags=(1,), types=()):
    return {"collection_id": collection, "tag_ids": list(tags), "type_ids": list(types)}


async def row(app, user_id):
    return await app.state.db.fetchone(
        "SELECT * FROM document_choices WHERE user_id = ?", (user_id,)
    )


def about_90_days_ago(text) -> bool:
    gap = datetime.now(UTC) - datetime.fromisoformat(text)
    return abs(gap - timedelta(days=90)) < timedelta(minutes=1)


async def test_choices_off_until_tag_or_type(pl):
    app, c, user, _, collection = pl
    r = await c.get("/api/v1/documents/choices")
    assert r.status_code == 200
    got = r.json()
    assert got["connected"] is True
    assert (got["collection_id"], got["tag_ids"], got["type_ids"]) == (None, [], [])
    assert got["tags"] == [{"id": 1, "name": "receipt"}, {"id": 2, "name": "manual"}]
    assert got["types"] == [{"id": 7, "name": "Invoice"}]
    r = await c.put("/api/v1/documents/choices", json=body(collection, (), ()))
    assert r.status_code == 200
    assert (await row(app, user.id))["cursor"] is None  # nothing chosen: nothing to follow
    r = await c.put("/api/v1/documents/choices", json=body(collection, (), (7,)))
    assert (await row(app, user.id))["cursor"] is not None


async def test_choices_when_not_connected(make_client):
    app, c = await make_client()
    await app.state.settings.update({"paperless_url": PL})
    await set_oidc_active(app)
    await login_as(c, admin=False)
    got = (await c.get("/api/v1/documents/choices")).json()
    assert got["connected"] is False and got["tags"] == [] and got["tag_ids"] == []
    r = await c.put("/api/v1/documents/choices", json=body("x"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_connected"


async def test_choices_collection_must_be_membership(pl):
    app, c, user, _, collection = pl
    other = "4c3fd0c2-0000-4000-8000-000000000001"
    for bad in (other, "not-a-uuid"):
        r = await c.put("/api/v1/documents/choices", json=body(bad))
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert await row(app, user.id) is None
    r = await c.put("/api/v1/documents/choices", json=body(collection, (2, 1, 1), (7,)))
    assert r.status_code == 200
    got = r.json()
    assert (got["collection_id"], got["tag_ids"], got["type_ids"]) == (collection, [1, 2], [7])


async def test_new_choices_reset_cursor_to_90_days(pl):
    app, c, user, _, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    assert about_90_days_ago((await row(app, user.id))["cursor"])
    await app.state.db.execute(
        "UPDATE document_choices SET cursor = ?, problem = 'old' WHERE user_id = ?",
        ("2026-12-01T00:00:00+00:00", user.id),
    )
    await c.put("/api/v1/documents/choices", json=body(collection, (2,)))
    again = await row(app, user.id)
    assert about_90_days_ago(again["cursor"]) and again["problem"] is None


async def test_saving_unchanged_choices_only_clears_the_problem(pl):
    app, c, user, _, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    await seed_receipts(app, user.id, collection)
    await app.state.db.execute(
        "UPDATE document_choices SET cursor = ?, problem = 'old' WHERE user_id = ?",
        ("2026-12-01T00:00:00+00:00", user.id),
    )
    assert (await c.put("/api/v1/documents/choices", json=body(collection))).status_code == 200
    again = await row(app, user.id)
    assert again["cursor"] == "2026-12-01T00:00:00+00:00" and again["problem"] is None
    assert await states(app, user.id) == [
        "queued",
        "ready",
        "saving",
        "failed",
        "saved",
        "dismissed",
    ]


async def seed_receipts(app, user_id, collection):
    for i, state in enumerate(("queued", "ready", "saving", "failed", "saved", "dismissed")):
        await app.state.db.execute(
            "INSERT INTO receipts (id, user_id, collection_id, doc_id, title, state, created_at) "
            "VALUES (?, ?, ?, ?, 'T', ?, '2026-12-01T00:00:00Z')",
            (f"r{user_id}-{i}", user_id, collection, i, state),
        )
        await app.state.db.execute(
            "INSERT INTO receipt_lines (id, receipt_id, position, text) VALUES (?, ?, 0, 'x')",
            (f"l{user_id}-{i}", f"r{user_id}-{i}"),
        )


async def states(app, user_id):
    rows = await app.state.db.fetchall(
        "SELECT state FROM receipts WHERE user_id = ? ORDER BY doc_id", (user_id,)
    )
    return [r["state"] for r in rows]


async def test_disconnect_drops_unsaved_receipts_keeps_saved(pl):
    app, c, user, _, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    await seed_receipts(app, user.id, collection)
    assert (await c.delete("/api/v1/me/connections/paperless")).status_code == 204
    assert await row(app, user.id) is None
    assert await states(app, user.id) == ["saving", "saved"]
    lines = await app.state.db.fetchall("SELECT receipt_id FROM receipt_lines")
    assert sorted(r["receipt_id"] for r in lines) == [f"r{user.id}-2", f"r{user.id}-4"]


async def test_reconnecting_same_account_keeps_choices_and_receipts(pl):
    app, c, user, fake, collection = pl
    fake.user("pl-new-token", "alex")
    await c.put("/api/v1/documents/choices", json=body(collection))
    await seed_receipts(app, user.id, collection)
    await app.state.db.execute(
        "UPDATE document_choices SET problem = 'Paperless turned the token down.'"
    )
    r = await c.put("/api/v1/me/connections/paperless", json={"token": "pl-new-token"})
    assert r.json()["ok"] is True
    got = await row(app, user.id)
    assert got["problem"] is None and got["tag_ids"] == "[1]"
    assert len(await states(app, user.id)) == 6


async def test_connecting_another_account_drops_them(pl):
    app, c, user, _, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    await seed_receipts(app, user.id, collection)
    r = await c.put("/api/v1/me/connections/paperless", json={"token": OTHER})
    assert r.json()["ok"] is True
    assert await row(app, user.id) is None
    assert await states(app, user.id) == ["saving", "saved"]


async def test_paperless_url_change_drops_everyones_choices(pl):
    app, c, user, _, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    await seed_receipts(app, user.id, collection)
    await app.state.settings.update({"paperless_url": "https://other-paperless.example.com"})
    assert await row(app, user.id) is None
    assert await states(app, user.id) == ["saving", "saved"]
    # The same address, spelled differently, is the same server.
    await app.state.settings.update({"paperless_url": PL})
    await c.put("/api/v1/me/connections/paperless", json={"token": TOKEN})
    await c.put("/api/v1/documents/choices", json=body(collection))
    await app.state.settings.update({"paperless_url": PL + "/"})
    assert await row(app, user.id) is not None


async def test_choices_never_return_the_token(pl):
    app, c, user, fake, collection = pl
    r = await c.put("/api/v1/documents/choices", json=body(collection))
    assert TOKEN not in r.text
    assert TOKEN not in (await c.get("/api/v1/documents/choices")).text
    fake.forced = httpx.Response(401, text=TOKEN)
    r = await c.get("/api/v1/documents/choices")
    assert TOKEN not in r.text
    assert r.json()["problem"] == "Paperless turned the token down. Reconnect it under Connections."
    assert (await row(app, user.id))["problem"] == r.json()["problem"]
    assert "paperless_token" not in r.text


async def test_choices_need_sign_in(make_client):
    _, c = await make_client()
    assert (await c.get("/api/v1/documents/choices")).status_code == 401
    assert (await c.put("/api/v1/documents/choices", json={})).status_code == 401


async def test_unreachable_paperless_is_flagged_not_stored(pl):
    app, c, user, fake, collection = pl
    await c.put("/api/v1/documents/choices", json=body(collection))
    assert (await c.get("/api/v1/documents/choices")).json()["unreachable"] is False
    fake.forced = httpx.Response(503, text="down")
    got = (await c.get("/api/v1/documents/choices")).json()
    assert got["unreachable"] is True and got["tags"] == [] and got["tag_ids"] == [1]
    assert got["problem"] is None
    fake.forced = None
    assert (await c.get("/api/v1/documents/choices")).json()["unreachable"] is False


async def test_missing_list_permission_is_not_a_refusal(pl):
    app, c, user, fake, collection = pl
    fake.deny = {"/tags/": 403, "/document_types/": 403}
    got = (await c.get("/api/v1/documents/choices")).json()
    assert got["tags"] == [] and got["problem"] is None
    assert (await row(app, user.id)) is None or (await row(app, user.id))["problem"] is None


async def test_choices_do_not_come_back_after_a_disconnect(pl):
    app, c, user, fake, collection = pl
    real = app.state.memberships.require

    async def require_then_disconnect(u, cid):
        found = await real(u, cid)
        await c.delete("/api/v1/me/connections/paperless")
        return found

    app.state.memberships.require = require_then_disconnect
    await c.put("/api/v1/documents/choices", json=body(collection))
    assert await row(app, user.id) is None
