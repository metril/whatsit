import asyncio

import httpx
import pytest
from conftest import age_memberships, connect_other


async def _places(hb):
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 200, r.text
    return r.json()


def _url(hb):
    return f"/api/v1/collections/{hb.collection}/places"


async def test_routes_need_sign_in(make_client):
    _, c = await make_client()
    assert (await c.get("/api/v1/collections")).status_code == 401
    cid = "00000000-0000-0000-0000-000000000001"
    assert (await c.get(f"/api/v1/collections/{cid}/places")).status_code == 401
    assert (
        await c.post(f"/api/v1/collections/{cid}/places", json={"name": "x"})
    ).status_code == 401


async def test_places_come_back_as_a_tree(hb):
    hb.fake.trees[hb.collection].extend([hb.fake.place("Garage", [hb.fake.place("Shelf B")])])
    tree = await _places(hb)
    assert [p["name"] for p in tree] == ["Garage"]
    assert tree[0]["children"][0]["name"] == "Shelf B" and tree[0]["children"][0]["children"] == []
    assert set(tree[0]) == {"id", "name", "children"}


async def test_ids_must_be_uuids(hb):
    assert (await hb.client.get("/api/v1/collections/nope/places")).status_code == 422
    r = await hb.client.post(_url(hb), json={"name": "x", "parent_id": "../x"})
    assert r.status_code == 422 and "../x" not in r.text


async def test_create_a_place(hb):
    r = await hb.client.post(_url(hb), json={"name": "  Garage ", "parent_id": None})
    assert r.status_code == 201
    made = r.json()
    assert made["name"] == "Garage" and made["children"] == []
    r = await hb.client.post(_url(hb), json={"name": "Shelf B", "parent_id": made["id"]})
    assert r.status_code == 201
    tree = await _places(hb)
    assert [c["name"] for c in tree[0]["children"]] == ["Shelf B"]


async def test_same_name_same_parent_is_409(hb):
    hb.fake.trees[hb.collection].append(hb.fake.place("Garage"))
    r = await hb.client.post(_url(hb), json={"name": "garage"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "place_exists"
    assert "Garage" in r.json()["error"]["message"]
    assert hb.fake.posts == []


async def test_unknown_parent_is_404(hb):
    r = await hb.client.post(_url(hb), json={"name": "x", "parent_id": hb.collection})
    assert r.status_code == 404 and hb.fake.posts == []


async def test_no_place_type_is_409(hb):
    other, _ = await connect_other(hb, "bea-key-0002")
    cid = hb.fake.collection("bea-key-0002", "NoRooms", types=False)
    r = await other.post(f"/api/v1/collections/{cid}/places", json={"name": "x"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_place_type"
    assert r.json()["error"]["message"] == (
        "Homebox has no location type in this collection. Add one there first."
    )
    await other.aclose()


async def test_lost_create_answer_returns_the_place_once(hb):
    hb.fake.lose_answer = True
    r = await hb.client.post(_url(hb), json={"name": "Attic"})
    assert r.status_code == 201 and r.json()["name"] == "Attic"
    assert len(hb.fake.posts) == 1
    hb.fake.lose_answer = False
    assert [p["name"] for p in await _places(hb)] == ["Attic"]


async def test_create_that_never_arrived_says_it_may_have_been_made(hb):
    hb.fake.drop_create = True
    r = await hb.client.post(_url(hb), json={"name": "Attic"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "homebox_unavailable"
    assert "may have been made" in r.json()["error"]["message"]


@pytest.mark.parametrize("name", ["", "   ", "\u00a0", "x" * 256, "a\nb", "a\x00b", None, 5])
async def test_place_name_limits(hb, name):
    r = await hb.client.post(_url(hb), json={"name": name})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert hb.fake.posts == []


async def test_place_name_of_255_is_fine(hb):
    r = await hb.client.post(_url(hb), json={"name": "x" * 255})
    assert r.status_code == 201


async def test_nothing_from_homebox_reaches_an_error(hb):
    hb.fake.forced = httpx.Response(500, text="secret internal detail alex-key-0001")
    await age_memberships(hb.app, 99999)
    r = await hb.client.get(_url(hb))
    assert "secret" not in r.text and "alex-key" not in r.text


@pytest.mark.parametrize("name", ["a\u200db", "x\u200cy", "tool\u00a0box", "👩\u200d🔧 shed", "ça"])
async def test_names_with_joiners_and_odd_spaces_are_fine(hb, name):
    r = await hb.client.post(_url(hb), json={"name": name})
    assert r.status_code == 201 and r.json()["name"] == name


async def test_two_people_creating_the_same_place_make_one(hb):
    results = await asyncio.gather(
        *(hb.client.post(_url(hb), json={"name": "Shed"}) for _ in range(2))
    )
    assert sorted(r.status_code for r in results) == [201, 409]
    assert len(hb.fake.posts) == 1


async def test_below_the_last_level_is_409_too_deep(hb):
    node = hb.fake.place("L11")
    for i in range(10, 0, -1):
        node = hb.fake.place(f"L{i}", [node])
    hb.fake.trees[hb.collection] = [node]
    deepest = node
    for _ in range(10):
        deepest = deepest["children"][0]
    r = await hb.client.post(_url(hb), json={"name": "x", "parent_id": deepest["id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "too_deep"
    assert hb.fake.posts == []


async def test_a_queued_create_does_not_outlive_a_disconnect(hb):
    hb.fake.post_gate = asyncio.Event()
    first = asyncio.ensure_future(hb.client.post(_url(hb), json={"name": "One"}))
    second = asyncio.ensure_future(hb.client.post(_url(hb), json={"name": "Two"}))
    lock = hb.app.state.memberships.place_lock(hb.collection)
    await hb.fake.post_waiting.wait()  # the first is being made
    while not lock._waiters:  # the second waits behind it
        await asyncio.sleep(0)
    assert (await hb.client.delete("/api/v1/me/connections/homebox")).status_code == 204
    hb.fake.post_gate.set()
    r1, r2 = await first, await second
    assert r1.status_code == 201
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "homebox_reconnect"
    assert [p["name"] for p in hb.fake.posts] == ["One"]


async def test_made_up_and_foreign_collections_add_no_locks(hb):
    other, _ = await connect_other(hb, "bea-key-0002", "Bea")
    memberships = hb.app.state.memberships
    made_up = "00000000-0000-0000-0000-00000000bbbb"
    for cid in (made_up, hb.collection):
        r = await other.post(f"/api/v1/collections/{cid}/places", json={"name": "x"})
        assert r.status_code == 404
    assert memberships._place_locks == {}
    assert hb.fake.posts == []
    await other.aclose()
