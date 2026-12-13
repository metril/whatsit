"""Tidy's API: a tidy is private to the person who started it."""

import json

import pytest
from conftest import age_memberships
from fake_homebox import new_id
from shoot import second_person
from test_tidy_pick import put

from whatsit.db import utcnow
from whatsit.saving import snapshot


async def make(
    hb, item_id, *, user=None, state="ready", fields=None, tags=(), place=None, seen=None
):
    """A tidy with one item, as the suggester leaves it."""
    user = user or hb.user
    tid, iid = new_id(), new_id()
    now = utcnow()
    db = hb.app.state.db
    if seen is None:
        seen = snapshot(hb.fake.items[hb.collection][item_id])
    result = {"fields": fields or {}, "tags": list(tags), "place": place}
    await db.execute(
        "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, touched_at) "
        "VALUES (?, ?, ?, 0, 0, ?, ?)",
        (tid, user.id, hb.collection, now, now),
    )
    ready = state in ("ready", "none")
    await db.execute(
        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, position, "
        "state, seen, result) VALUES (?, ?, ?, ?, ?, 'x', 0, ?, ?, ?)",
        (iid, tid, user.id, hb.collection, item_id, state,
         json.dumps(seen) if ready else None, json.dumps(result) if state == "ready" else None),
    )  # fmt: skip
    return tid, iid


def item_url(tid, iid, tail=""):
    return f"/api/v1/tidies/{tid}/items/{iid}{tail}"


def list_url(hb):
    return f"/api/v1/collections/{hb.collection}/tidies"


async def revision(hb, iid) -> int:
    return (await hb.app.state.db.fetchone(
        "SELECT revision FROM tidy_items WHERE id = ?", (iid,)))["revision"]  # fmt: skip


async def test_list_shows_only_own_tidies(hb):
    mine = put(hb, "Drill")
    theirs = put(hb, "Saw")
    bea, bea_user = await second_person(hb)
    t1, _ = await make(hb, mine)
    t2, _ = await make(hb, theirs, user=bea_user)
    got = (await hb.client.get(list_url(hb))).json()
    assert [t["id"] for t in got] == [t1]
    other = (await bea.get(list_url(hb))).json()
    assert [t["id"] for t in other] == [t2]
    assert (await hb.client.get(f"/api/v1/tidies/{t1}")).json()["items"][0]["item_id"] == mine
    await bea.aclose()


async def test_other_person_gets_404_on_every_tidy_route(hb):
    item = put(hb, "Drill")
    bea, _ = await second_person(hb)
    tid, iid = await make(hb, item)
    calls = [
        ("GET", f"/api/v1/tidies/{tid}", None),
        ("GET", item_url(tid, iid), None),
        ("POST", item_url(tid, iid, "/again"), {"revision": 1}),
        ("POST", item_url(tid, iid, "/dismiss"), {"revision": 1}),
    ]
    for method, url, body in calls:
        r = await bea.request(method, url, **({"json": body} if body else {}))
        assert r.status_code == 404, (method, url)
        assert r.json() == {"error": {"code": "not_found", "message": "Not found"}}
    assert await revision(hb, iid) == 1  # nothing moved
    # a real tidy with the wrong item id, or an item under the wrong tidy, is a 404 too
    other, other_iid = await make(hb, put(hb, "Saw"))
    assert (await hb.client.get(item_url(tid, other_iid))).status_code == 404
    assert (await hb.client.get(item_url(other, iid))).status_code == 404
    await bea.aclose()


async def test_view_reads_now_and_marks_changed(hb):
    item = put(hb, "IMG_1", description="Old words")
    fields = {
        "name": {"value": "Cordless drill", "reason": "file name", "sure": True},
        "description": {"value": "Steel head.", "reason": "", "sure": False},
    }
    tid, iid = await make(hb, item, fields=fields)
    hb.fake.items[hb.collection][item]["description"] = "Edited in Homebox"
    calls = len(hb.fake.calls)
    got = (await hb.client.get(item_url(tid, iid))).json()
    assert len(hb.fake.calls) > calls and all(c[0] == "GET" for c in hb.fake.calls)
    by = {s["field"]: s for s in got["suggestions"]}
    assert by["name"]["now"] == "IMG_1" and by["name"]["changed"] is False
    assert by["description"]["now"] == "Edited in Homebox" and by["description"]["changed"] is True
    assert by["name"]["value"] == "Cordless drill" and by["name"]["sure"] is True
    assert got["state"] == "ready" and got["revision"] == 1


async def test_view_marks_fills_for_empty_fields(hb):
    item = put(hb, "Drill", description="", notes="Some notes")
    fields = {
        "description": {"value": "Steel head.", "reason": "", "sure": False},
        "notes": {"value": "Better notes", "reason": "", "sure": False},
    }
    tid, iid = await make(hb, item, fields=fields)
    got = (await hb.client.get(item_url(tid, iid))).json()
    by = {s["field"]: s for s in got["suggestions"]}
    assert by["description"]["fills"] is True and by["notes"]["fills"] is False


async def test_place_paths_by_code(hb):
    shed = hb.fake.place("Shed")
    bench = hb.fake.place("Bench")
    garage = hb.fake.place("Garage", [bench])
    hb.fake.trees[hb.collection] = [garage, shed]
    item = put(hb, "Drill", shed, parent={"id": shed["id"]})
    tags = [{"id": new_id(), "name": "tools", "new": False, "sure": True}]
    tid, iid = await make(
        hb, item, tags=tags, place={"id": bench["id"], "reason": "tools live here"}
    )
    got = (await hb.client.get(item_url(tid, iid))).json()
    assert got["place"] == {
        "id": bench["id"], "path": ["Garage", "Bench"], "now": ["Shed"],
        "reason": "tools live here", "changed": False,
    }  # fmt: skip
    assert got["tags"] == tags
    hb.fake.items[hb.collection][item]["parent"] = {"id": garage["id"]}
    hb.fake.items[hb.collection][item]["location"] = {"id": garage["id"]}
    moved = (await hb.client.get(item_url(tid, iid))).json()
    assert moved["place"]["now"] == ["Garage"] and moved["place"]["changed"] is True


async def test_again_requeues(hb):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, fields={"name": {"value": "Z", "reason": "", "sure": True}})
    db = hb.app.state.db
    await db.execute("UPDATE tidy_items SET attempts = 2, problem = 'x' WHERE id = ?", (iid,))
    got = (await hb.client.post(item_url(tid, iid, "/again"), json={"revision": 1})).json()
    assert got["state"] == "queued" and got["revision"] == 2 and got["suggestions"] == []
    r = await db.fetchone("SELECT * FROM tidy_items WHERE id = ?", (iid,))
    assert (r["result"], r["seen"], r["attempts"], r["problem"]) == (None, None, 0, None)
    # queued already: nothing to ask again
    again = await hb.client.post(item_url(tid, iid, "/again"), json={"revision": 2})
    assert again.status_code == 409 and again.json()["error"]["code"] == "not_changeable"


async def test_dismiss(hb):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, fields={"name": {"value": "Z", "reason": "", "sure": True}})
    r = await hb.client.post(item_url(tid, iid, "/dismiss"), json={"revision": 1})
    assert r.status_code == 200
    assert (r.json()["state"], r.json()["revision"]) == ("dismissed", 2)
    # twice is fine and changes nothing
    r = await hb.client.post(item_url(tid, iid, "/dismiss"), json={"revision": 1})
    assert r.status_code == 200 and r.json()["revision"] == 2
    # a dismissed item can be asked again, once it is not open elsewhere
    r = await hb.client.post(item_url(tid, iid, "/again"), json={"revision": 2})
    assert r.json()["state"] == "queued"


@pytest.mark.parametrize("tail", ["/again", "/dismiss"])
async def test_stale_revision_409(hb, tail):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, fields={"name": {"value": "Z", "reason": "", "sure": True}})
    r = await hb.client.post(item_url(tid, iid, tail), json={"revision": 7})
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale"
    assert await revision(hb, iid) == 1


async def test_no_key_in_any_tidy_response(hb):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, fields={"name": {"value": "Z", "reason": "", "sure": True}})
    bodies = [
        (await hb.client.get(list_url(hb))).text,
        (await hb.client.get(f"/api/v1/tidies/{tid}")).text,
        (await hb.client.get(item_url(tid, iid))).text,
        (await hb.client.post(item_url(tid, iid, "/dismiss"), json={"revision": 1})).text,
    ]
    for text in bodies:
        assert hb.key not in text
        assert "api_key" not in text and "token" not in text.lower()


async def test_a_removed_member_cannot_read_a_stored_tidy(hb):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item)
    assert (await hb.client.get(f"/api/v1/tidies/{tid}")).status_code == 200
    hb.fake.keys[hb.key] = []  # Homebox no longer lists the collection for this key
    await age_memberships(hb.app, 9999)
    r = await hb.client.get(f"/api/v1/tidies/{tid}")
    assert r.status_code == 404
    assert (await hb.client.get(list_url(hb))).status_code == 404
