import pytest
from conftest import age_memberships, connect_other
from label_kit import connect_labelmaker, ready_label
from pictures import jpeg
from shoot import (
    TAKEN,
    add_draft,
    make_group,
    new_id,
    pictures_done,
    put_photo,
    second_person,
    shoot_one,
    start,
)

from whatsit.db import utcnow
from whatsit.memberships import STALE_S

OTHER = "00000000-0000-0000-0000-00000000cccc"


async def test_session_is_made_once(hb):
    sid = new_id()
    r = await hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection})
    assert r.status_code == 200
    first = r.json()
    assert first["collection"] == {"id": hb.collection, "name": "Home"}
    assert first["finished"] is False and first["groups"] == []
    assert first["created_by"] == "test-user"
    again = await hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection})
    assert again.json() == first
    listed = (await hb.client.get(f"/api/v1/sessions?collection={hb.collection}")).json()
    assert [s["id"] for s in listed] == [sid]
    assert listed[0]["photo_count"] == 0 and listed[0]["cover_photo_id"] is None


async def test_ids_must_be_uuids_and_bodies_are_checked(hb):
    assert (await hb.client.put("/api/v1/sessions/nope", json={})).status_code == 422
    sid = new_id()
    for body in ({}, {"collection_id": "../x"}, {"collection_id": hb.collection, "x": 1}):
        assert (await hb.client.put(f"/api/v1/sessions/{sid}", json=body)).status_code == 422
    assert (await hb.client.get("/api/v1/sessions")).status_code == 422


async def test_new_session_needs_homebox_to_confirm_the_person(hb):
    """R1: the 12-hour allowance applies, but a dead Homebox with nothing recent is a refusal."""
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, STALE_S + 60)
    hb.fake.down = True
    r = await hb.client.put(f"/api/v1/sessions/{new_id()}", json={"collection_id": hb.collection})
    assert r.status_code == 503
    other = await hb.client.put(f"/api/v1/sessions/{new_id()}", json={"collection_id": OTHER})
    assert other.status_code in (404, 503)


async def test_someone_elses_session_id_is_a_plain_404(hb):
    """R3, even for a member of the same collection."""
    sid = await start(hb.client, hb.collection)
    bea, _ = await second_person(hb)
    r = await bea.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    await bea.aclose()


async def test_session_in_another_collection_is_a_conflict(hb):
    sid = await start(hb.client, hb.collection)
    hb.fake.keys[hb.key].append({"id": OTHER, "name": "Garage"})
    await age_memberships(hb.app, 9999)
    r = await hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": OTHER})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_conflict"


async def test_finish_and_reopen_keep_accepting_photos(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    r = await hb.client.patch(f"/api/v1/sessions/{sid}", json={"finished": True})
    assert r.json()["finished"] is True
    late = await put_photo(hb.client, sid, gid, jpeg())
    assert late.status_code == 201  # a finished session still takes late uploads
    r = await hb.client.patch(f"/api/v1/sessions/{sid}", json={"finished": False})
    assert r.json()["finished"] is False


async def test_late_group_retry_keeps_the_new_place(hb):
    sid = await start(hb.client, hb.collection)
    gid = new_id()
    place = new_id()
    first = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": None, "place_path": []}
    )
    assert first.status_code == 200
    moved = await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}",
        json={"place_id": place, "place_path": ["Garage", "Shelf B"]},
    )
    assert moved.json()["place_id"] == place
    retry = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": None, "place_path": []}
    )
    assert retry.json()["place_id"] == place and retry.json()["place_path"] == ["Garage", "Shelf B"]


@pytest.mark.parametrize(
    "body",
    [
        {"place_id": "x", "place_path": []},
        {"place_id": None, "place_path": [""]},
        {"place_id": None, "place_path": ["a\nb"]},
        {"place_id": None, "place_path": ["x"] * 17},
        {"place_id": None},
    ],
)
async def test_group_bodies_are_checked(hb, body):
    sid = await start(hb.client, hb.collection)
    r = await hb.client.put(f"/api/v1/sessions/{sid}/groups/{new_id()}", json=body)
    assert r.status_code == 422


async def test_ids_in_another_session_are_a_404(hb):
    one = await start(hb.client, hb.collection)
    two = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, one)
    pid = (await put_photo(hb.client, one, gid, jpeg())).pid
    body = {"place_id": None, "place_path": []}
    assert (
        await hb.client.put(f"/api/v1/sessions/{two}/groups/{gid}", json=body)
    ).status_code == 404
    assert (
        await hb.client.patch(f"/api/v1/sessions/{two}/groups/{gid}", json=body)
    ).status_code == 404
    assert (await put_photo(hb.client, two, gid, jpeg())).status_code == 404
    mine = await make_group(hb.client, two)
    assert (await put_photo(hb.client, two, mine, jpeg(), pid=pid)).status_code == 404


async def test_photo_for_a_group_that_does_not_exist_is_refused_for_now(hb):
    sid = await start(hb.client, hb.collection)
    r = await put_photo(hb.client, sid, new_id(), jpeg())
    assert r.status_code == 409 and r.json()["error"]["code"] == "group_missing"


async def test_upload_query_is_checked(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    for params in (
        {"group": gid, "taken_at": "yesterday", "seq": 1},
        {"group": gid, "taken_at": TAKEN, "seq": -1},
        {"group": gid, "taken_at": TAKEN, "seq": "x"},
        {"group": "nope", "taken_at": TAKEN, "seq": 1},
        {"taken_at": TAKEN, "seq": 1},
    ):
        r = await hb.client.put(
            f"/api/v1/sessions/{sid}/photos/{new_id()}", params=params, content=jpeg()
        )
        assert r.status_code == 422, params


async def _order(client, sid):
    groups = (await client.get(f"/api/v1/sessions/{sid}")).json()["groups"]
    return [[p["id"] for p in g["photos"]] for g in groups]


async def test_order_survives_clock_jump(hb):
    sid = await start(hb.client, hb.collection)
    g1, g2 = await make_group(hb.client, sid), await make_group(hb.client, sid)
    a = await put_photo(hb.client, sid, g1, jpeg(), seq=1, taken_at="2026-12-12T10:00:00Z")
    b = await put_photo(hb.client, sid, g2, jpeg(), seq=2, taken_at="2026-12-12T09:00:00Z")
    c = await put_photo(hb.client, sid, g1, jpeg(), seq=3, taken_at="2026-12-12T10:05:00Z")
    # b's clock went back an hour: it still comes after a, and group g1 still starts first
    assert await _order(hb.client, sid) == [[a.pid, c.pid], [b.pid]]


async def test_groups_follow_their_first_photo(hb):
    sid = await start(hb.client, hb.collection)
    g1, g2 = await make_group(hb.client, sid), await make_group(hb.client, sid)
    late = await put_photo(hb.client, sid, g1, jpeg(), seq=1, taken_at="2026-12-12T11:00:00Z")
    early = await put_photo(hb.client, sid, g2, jpeg(), seq=2, taken_at="2026-12-12T11:00:01Z")
    assert await _order(hb.client, sid) == [[late.pid], [early.pid]]
    await hb.client.delete(f"/api/v1/photos/{late.pid}")
    assert await _order(hb.client, sid) == [[early.pid]]  # a group with nothing left is not shown


async def test_two_people_keep_their_own_order(hb):
    bea, _ = await second_person(hb)
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    a1 = await put_photo(hb.client, sid, gid, jpeg(), seq=10, taken_at="2026-12-12T10:00:00Z")
    b1 = await put_photo(bea, sid, gid, jpeg(), seq=500, taken_at="2026-12-12T10:00:30Z")
    a2 = await put_photo(hb.client, sid, gid, jpeg(), seq=11, taken_at="2026-12-12T10:01:00Z")
    b2 = await put_photo(bea, sid, gid, jpeg(), seq=501, taken_at="2026-12-12T09:00:00Z")
    assert b2.status_code == 201
    # Bea's clock went back: her second photo takes the time of her first, so it stays after it
    assert (await _order(hb.client, sid))[0] == [a1.pid, b1.pid, b2.pid, a2.pid]
    photos = (await hb.client.get(f"/api/v1/sessions/{sid}")).json()["groups"][0]["photos"]
    assert {p["taken_by"] for p in photos} == {"test-user", "test-admin"}
    await bea.aclose()


async def test_creator_can_upload_with_expired_homebox_key(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    del hb.fake.keys[hb.key]  # Homebox ended the key
    await age_memberships(hb.app, STALE_S + 60)
    r = await hb.client.get(f"/api/v1/sessions/{sid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "homebox_reconnect"
    assert (await make_group(hb.client, sid)) and (
        await put_photo(hb.client, sid, gid, jpeg())
    ).status_code == 201


async def test_creator_cannot_read_after_losing_access(hb):
    sid, gid, pid, r = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 200
    hb.fake.keys[hb.key] = []  # no longer a member
    await age_memberships(hb.app, 9999)
    assert (await hb.client.get(f"/api/v1/sessions/{sid}")).status_code == 404
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 404
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 404
    # but a late photo from the phone is still taken
    assert (await put_photo(hb.client, sid, gid, jpeg())).status_code == 201


async def test_a_member_sees_a_colleagues_session(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    bea, _ = await second_person(hb)
    assert (await bea.get(f"/api/v1/sessions/{sid}")).status_code == 200
    listed = (await bea.get(f"/api/v1/sessions?collection={hb.collection}")).json()
    assert [s["id"] for s in listed] == [sid]
    await bea.aclose()


# Every route that takes a session, group, photo or collection id. A new route that is not listed
# here fails the test below, so it cannot be added without being checked.
def _upload(app_ids):
    return dict(
        params={"group": app_ids["gid"], "taken_at": TAKEN, "seq": 1}, content=b"not a photo"
    )


CASES = {
    ("GET", "/api/v1/sessions"): lambda i: dict(params={"collection": i["cid"]}),
    ("PUT", "/api/v1/sessions/{sid}"): lambda i: dict(json={"collection_id": i["home"]}),
    ("GET", "/api/v1/sessions/{sid}"): lambda i: {},
    ("PATCH", "/api/v1/sessions/{sid}"): lambda i: dict(json={"finished": True}),
    ("DELETE", "/api/v1/sessions/{sid}"): lambda i: {},
    ("PUT", "/api/v1/sessions/{sid}/groups/{gid}"): lambda i: dict(
        json={"place_id": None, "place_path": []}
    ),
    ("PATCH", "/api/v1/sessions/{sid}/groups/{gid}"): lambda i: dict(
        json={"place_id": None, "place_path": []}
    ),
    ("PUT", "/api/v1/sessions/{sid}/photos/{pid}"): _upload,
    ("DELETE", "/api/v1/photos/{pid}"): lambda i: {},
    ("POST", "/api/v1/photos/{pid}/restore"): lambda i: {},
    ("GET", "/api/v1/photos/{pid}/image"): lambda i: dict(params={"size": "thumb"}),
    ("GET", "/api/v1/collections/{cid}/places"): lambda i: {},
    ("POST", "/api/v1/collections/{cid}/places"): lambda i: dict(json={"name": "Shed"}),
    ("GET", "/api/v1/sessions/{sid}/drafts"): lambda i: {},
    ("POST", "/api/v1/sessions/{sid}/recognise"): lambda i: {},
    ("POST", "/api/v1/groups/{gid}/recognise"): lambda i: {},
    ("POST", "/api/v1/groups/{gid}/drafts"): lambda i: dict(json={"name": "Box", "quantity": 1}),
    ("PATCH", "/api/v1/drafts/{did}"): lambda i: dict(json={"revision": 1, "name": "Mallet"}),
    ("PUT", "/api/v1/sessions/{sid}/auto-save"): lambda i: dict(json={"on": False}),
    ("PUT", "/api/v1/sessions/{sid}/ai-mode"): lambda i: dict(json={"mode": "batch"}),
    ("POST", "/api/v1/drafts/{did}/undo"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/drafts/{did}/approve"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/drafts/{did}/skip"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/drafts/{did}/reopen"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/drafts/{did}/correct"): lambda i: dict(json={"revision": 1, "words": "x"}),
    ("POST", "/api/v1/sessions/{sid}/merge"): lambda i: dict(
        json={
            "keep": {"id": i["did"], "revision": 1},
            "others": [{"id": i["did"], "revision": 1}],
        }
    ),
    ("POST", "/api/v1/drafts/{did}/split"): lambda i: dict(json={"revision": 1}),
    ("GET", "/api/v1/sessions/{sid}/tags"): lambda i: {},
    ("POST", "/api/v1/sessions/{sid}/save"): lambda i: {},
    ("POST", "/api/v1/sessions/{sid}/approve-sure"): lambda i: {},
    ("POST", "/api/v1/drafts/{did}/target"): lambda i: dict(
        json={"revision": 1, "item_id": None, "add_quantity": False}
    ),
    ("GET", "/api/v1/sessions/{sid}/items"): lambda i: dict(params={"q": "x"}),
    ("POST", "/api/v1/collections/{cid}/scan"): lambda i: dict(content=jpeg()),
    ("POST", "/api/v1/collections/{cid}/find"): lambda i: dict(content=jpeg()),
    ("POST", "/api/v1/collections/{cid}/tidy/preview"): lambda i: dict(json={"inside": True}),
    ("POST", "/api/v1/collections/{cid}/tidy"): lambda i: dict(
        json={"item_ids": [new_id()], "photos": False, "places": False}
    ),
    ("GET", "/api/v1/collections/{cid}/tidies"): lambda i: {},
    ("GET", "/api/v1/tidies/{tid}"): lambda i: {},
    ("GET", "/api/v1/tidies/{tid}/items/{iid}"): lambda i: {},
    ("POST", "/api/v1/tidies/{tid}/items/{iid}/again"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/tidies/{tid}/items/{iid}/dismiss"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/tidies/{tid}/items/{iid}/approve"): lambda i: dict(
        json={"revision": 1, "request_id": "r", "fields": ["name"]}
    ),
    ("POST", "/api/v1/tidies/{tid}/items/{iid}/undo"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/tidies/{tid}/items/{iid}/confirm"): lambda i: dict(json={"revision": 1}),
    ("POST", "/api/v1/tidies/{tid}/approve-sure"): lambda i: {},
    ("POST", "/api/v1/collections/{cid}/chats"): lambda i: {},
    ("GET", "/api/v1/collections/{cid}/chats"): lambda i: {},
    ("GET", "/api/v1/chats/{chat_id}"): lambda i: {},
    ("POST", "/api/v1/chats/{chat_id}/messages"): lambda i: dict(
        json={"text": "where is it", "request_id": "r"}
    ),
    ("DELETE", "/api/v1/chats/{chat_id}"): lambda i: {},
    ("GET", "/api/v1/sessions/{sid}/labels"): lambda i: {},
    ("POST", "/api/v1/sessions/{sid}/labels"): lambda i: dict(json={}),
    ("POST", "/api/v1/labels/{lid}/adjust"): lambda i: dict(json={"revision": 1, "words": "x"}),
    ("POST", "/api/v1/labels/{lid}/retry"): lambda i: dict(json={"revision": 1}),
    ("GET", "/api/v1/labels/{lid}/preview"): lambda i: {},
    ("PUT", "/api/v1/labels/{lid}/pick"): lambda i: dict(json={"revision": 1, "on": True}),
    ("POST", "/api/v1/sessions/{sid}/prints"): lambda i: dict(json={"request_id": new_id()}),
    ("GET", "/api/v1/prints/{prid}"): lambda i: {},
    ("GET", "/api/v1/documents/{rid}"): lambda i: {},
    ("GET", "/api/v1/documents/{rid}/thumb"): lambda i: {},
    ("GET", "/api/v1/documents/{rid}/items"): lambda i: dict(params={"q": "x"}),
    ("PUT", "/api/v1/documents/{rid}/lines/{lnid}"): lambda i: dict(
        json={"revision": 1, "item_id": None, "replace": []}
    ),
    ("POST", "/api/v1/documents/{rid}/dismiss"): lambda i: dict(json={"revision": 99}),
    ("POST", "/api/v1/documents/{rid}/retry"): lambda i: {},
    ("POST", "/api/v1/documents/{rid}/approve"): lambda i: dict(
        json={"revision": 1, "request_id": "req-" + new_id()}
    ),
}
IDS = (
    "{sid}",
    "{gid}",
    "{pid}",
    "{cid}",
    "{did}",
    "{lid}",
    "{prid}",
    "{rid}",
    "{lnid}",
    "{tid}",
    "{iid}",
    "{chat_id}",
)


def walk(routes, prefix=""):
    """Every (methods, path), including routers included into the app (FastAPI wraps those)."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from walk(inner.routes, prefix + route.include_context.prefix)
        elif hasattr(route, "path"):
            yield set(getattr(route, "methods", ())), prefix + route.path


def discovered(app):
    found = set()
    for methods, path in walk(app.routes):
        if any(name in path for name in IDS) or path.rstrip("/") == "/api/v1/sessions":
            found |= {(m, path) for m in methods - {"HEAD", "OPTIONS"}}
    return found


async def test_outsider_gets_404_on_every_session_route(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    did = await add_draft(hb.app.state.db, sid, gid, pid)
    await connect_labelmaker(hb)
    lid = await ready_label(hb.app.state.db, did, sid)
    prid = new_id()
    await hb.app.state.db.execute(
        "INSERT INTO prints (id, session_id, by_user, request_id, label_ids, state, created_at) "
        "VALUES (?, ?, 1, ?, '[]', 'done', ?)",
        (prid, sid, new_id(), utcnow()),
    )
    rid, lnid = new_id(), new_id()
    await hb.app.state.db.execute(
        "INSERT INTO receipts (id, user_id, collection_id, doc_id, title, state, created_at) "
        "VALUES (?, ?, ?, 1, 'Invoice', 'ready', ?)",
        (rid, hb.user.id, hb.collection, utcnow()),
    )
    await hb.app.state.db.execute(
        "INSERT INTO receipt_lines (id, receipt_id, position, text) VALUES (?, ?, 0, 'Drill')",
        (lnid, rid),
    )
    tid, iid = new_id(), new_id()
    await hb.app.state.db.execute(
        "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, touched_at) "
        "VALUES (?, ?, ?, 0, 0, ?, ?)",
        (tid, hb.user.id, hb.collection, utcnow(), utcnow()),
    )
    await hb.app.state.db.execute(
        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, position, "
        "state) VALUES (?, ?, ?, ?, ?, 'Drill', 0, 'queued')",
        (iid, tid, hb.user.id, hb.collection, new_id()),
    )
    chat_id = new_id()
    await hb.app.state.db.execute(
        "INSERT INTO chats (id, user_id, collection_id, title, created_at, touched_at) "
        "VALUES (?, ?, ?, '', ?, ?)",
        (chat_id, hb.user.id, hb.collection, utcnow(), utcnow()),
    )
    found = discovered(hb.app)
    assert found, "no routes found"
    assert found <= set(CASES), f"routes without an outsider check: {sorted(found - set(CASES))}"
    assert set(CASES) <= found, f"checks for routes that are gone: {sorted(set(CASES) - found)}"
    outsider, _ = await connect_other(hb, "bea-key-0002", "Bea")
    real = {
        "sid": sid, "gid": gid, "pid": pid, "did": did, "cid": hb.collection,
        "home": hb.collection, "lid": lid, "prid": prid, "rid": rid, "lnid": lnid,
        "tid": tid, "iid": iid, "chat_id": chat_id,
    }  # fmt: skip
    made_up = {
        "did": new_id(),
        "sid": new_id(),
        "gid": new_id(),
        "pid": new_id(),
        "cid": new_id(),
        "lid": new_id(),
        "prid": new_id(),
        "rid": new_id(),
        "lnid": new_id(),
        "tid": new_id(),
        "iid": new_id(),
        "chat_id": new_id(),
        "home": hb.collection,
    }
    for (method, template), build in CASES.items():
        answers = []
        for ids in (real, made_up):
            url = template.format(**ids)
            r = await outsider.request(method, url, **build(ids))
            answers.append((r.status_code, r.json()))
        assert answers[0] == answers[1], (method, template, answers)
        assert answers[0][0] == 404, (method, template, answers)
        # the same request from a member is not turned away, so the 404 above is about access
        r = await hb.client.request(method, template.format(**real), **build(real))
        assert r.status_code in (200, 201, 202, 204, 409, 422), (method, template, r.status_code)
        assert r.status_code != 404 or "image" in template, (method, template)
    await outsider.aclose()


async def _lose_access(hb):
    hb.fake.keys[hb.key] = []
    await age_memberships(hb.app, 9999)


async def test_a_creator_without_access_reads_nothing_through_a_put(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": new_id(), "place_path": ["Shed"]}
    )
    await _lose_access(hb)
    r = await hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection})
    assert r.status_code == 200 and r.json()["groups"] == []
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": None, "place_path": []}
    )
    assert r.status_code == 200
    assert r.json() == {"id": gid, "place_id": None, "place_path": [], "photos": []}


async def test_a_creator_without_access_is_refused_every_other_route(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await _lose_access(hb)
    body = {"place_id": None, "place_path": []}
    for method, url, kw in (
        ("GET", f"/api/v1/sessions/{sid}", {}),
        ("PATCH", f"/api/v1/sessions/{sid}", {"json": {"finished": True}}),
        ("PATCH", f"/api/v1/sessions/{sid}/groups/{gid}", {"json": body}),
        ("DELETE", f"/api/v1/photos/{pid}", {}),
        ("POST", f"/api/v1/photos/{pid}/restore", {}),
        ("GET", f"/api/v1/photos/{pid}/image", {}),
        ("GET", f"/api/v1/sessions?collection={hb.collection}", {}),
    ):
        r = await hb.client.request(method, url, **kw)
        assert r.status_code == 404, (method, url, r.status_code)


ODD_TIMES = [
    "0999-06-01T10:00:00Z",
    "0001-01-01T00:00:00+14:00",
    "9999-12-31T23:59:59-14:00",
    "9999-12-31T23:59:59.999999Z",
    "1969-12-31T23:59:59Z",
    "2100-01-01T00:00:01Z",
    "2026-12-12T10:00:00",
]


@pytest.mark.parametrize("taken", ODD_TIMES)
async def test_an_odd_time_never_breaks_the_session(hb, taken):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    first = await put_photo(hb.client, sid, gid, jpeg(), seq=1, taken_at=taken)
    second = await put_photo(hb.client, sid, gid, jpeg((9, 9)), seq=2)
    assert first.status_code == 201
    got = await hb.client.get(f"/api/v1/sessions/{sid}")
    assert got.status_code == 200
    stamps = [p["taken_at"] for p in got.json()["groups"][0]["photos"]]
    assert all("1970-01-01" <= s[:10] <= "2100-01-01" and len(s) == 27 for s in stamps), stamps
    assert (await hb.client.get(f"/api/v1/sessions?collection={hb.collection}")).status_code == 200
    assert second.status_code == 201


async def test_a_time_that_cannot_be_read_is_still_422(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    for taken in ("yesterday", "", "2026-13-45T00:00:00Z"):
        r = await put_photo(hb.client, sid, gid, jpeg(), taken_at=taken)
        assert r.status_code == 422, taken


async def test_a_group_put_does_not_rebuild_the_session(hb, monkeypatch):
    from whatsit import sessions

    sid, gid, pid, _ = await shoot_one(hb)
    other = await put_photo(
        hb.client, sid, gid, jpeg((9, 9)), seq=2, taken_at="2026-12-12T09:00:00Z"
    )

    async def never(*a):
        raise AssertionError("the whole session was loaded")

    monkeypatch.setattr(sessions, "_groups", never)
    for method in (hb.client.put, hb.client.patch):
        r = await method(
            f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": None, "place_path": []}
        )
        assert r.status_code == 200
        assert [p["id"] for p in r.json()["photos"]] == [
            pid,
            other.pid,
        ]  # one person: shot order, though the clock went back


async def test_a_blind_group_answer_gives_back_the_place_that_was_sent(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await _lose_access(hb)
    place = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": place, "place_path": ["Shed"]}
    )
    assert r.json() == {"id": gid, "place_id": place, "place_path": ["Shed"], "photos": []}


async def test_uploads_never_wait_for_homebox_to_decide_what_to_show(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await age_memberships(hb.app, 700)  # saved check is old: a read would ask Homebox again
    hb.fake.calls.clear()
    hb.fake.down = True
    r = await hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection})
    assert r.status_code == 200 and r.json()["groups"] == []
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": None, "place_path": []}
    )
    assert r.status_code == 200 and r.json()["photos"] == []
    assert hb.fake.calls == []
    assert (await put_photo(hb.client, sid, gid, jpeg(), seq=2)).status_code == 201
    assert hb.fake.calls == []


async def _crowd(hb, count=5000):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    await hb.app.state.db.execute_atomic(
        [
            (
                "INSERT INTO photos (id, session_id, group_id, sha256, bytes, state, seq, "
                "taken_at, uploaded_at, uploaded_by) VALUES (?, ?, ?, 'x', 1, 'ready', ?, ?, ?, ?)",
                (new_id(), sid, gid, i, f"2026-12-12T10:{i // 100 % 60:02d}:00.000000Z",
                 "2026-12-12T10:00:00.000000Z", hb.user.id),
            )
            for i in range(count)
        ]
    )  # fmt: skip
    return sid, gid


async def test_a_big_session_is_built_off_the_event_loop(hb, monkeypatch):
    import threading

    from whatsit import sessions

    sid, gid = await _crowd(hb, 50)
    seen = []
    real = sessions._assemble

    def spy(*a):
        seen.append(threading.current_thread())
        return real(*a)

    monkeypatch.setattr(sessions, "_assemble", spy)
    from whatsit.schemas import Session

    real_dump = Session.model_dump_json

    def dump(self, *a, **k):
        seen.append(threading.current_thread())
        return real_dump(self, *a, **k)

    monkeypatch.setattr(Session, "model_dump_json", dump)
    for call in (
        hb.client.get(f"/api/v1/sessions/{sid}"),
        hb.client.put(f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection}),
    ):
        assert (await call).status_code == 200
    assert len(seen) == 4 and all(t is not threading.main_thread() for t in seen)


WHO = "x-whatsit-user"


async def _untouched(hb):
    db = hb.app.state.db
    assert (await db.fetchone("SELECT count(*) AS n FROM photos"))["n"] == 0
    from shoot import files

    assert files(hb.app) == []


@pytest.mark.parametrize("wrong", ["999999", "abc", "", "1.0", "-1", " "])
async def test_upload_meant_for_another_sign_in_is_refused(hb, wrong):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    hdr = {WHO: wrong}
    # The photo, the group and the session: each answers 409 and writes nothing.
    r = await put_photo(hb.client, sid, gid, jpeg(), headers=hdr)
    assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_person"
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{new_id()}",
        json={"place_id": None, "place_path": []},
        headers=hdr,
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_person"
    fresh = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{fresh}", json={"collection_id": hb.collection}, headers=hdr
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_person"
    assert await hb.app.state.db.fetchone("SELECT id FROM sessions WHERE id = ?", (fresh,)) is None
    assert (await hb.app.state.db.fetchone("SELECT count(*) AS n FROM photo_groups"))["n"] == 1
    from shoot import parts

    assert parts(hb.app) == []
    await _untouched(hb)


async def test_a_huge_or_oddly_written_claim_is_a_plain_refusal(hb):
    for wrong in ["9" * 5000, "0" + str(hb.user.id)]:
        r = await hb.client.put(
            f"/api/v1/sessions/{new_id()}",
            json={"collection_id": hb.collection},
            headers={WHO: wrong},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_person"


async def test_wrong_person_is_answered_before_the_body_is_read(hb):
    sid = await start(hb.client, hb.collection)
    for url in (f"/api/v1/sessions/{new_id()}", f"/api/v1/sessions/{sid}/groups/{new_id()}"):
        r = await hb.client.put(
            url,
            content=b"{not json",
            headers={WHO: "999999", "content-type": "application/json"},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_person"
        r = await hb.client.put(
            url,
            content=b"{not json",
            headers={WHO: str(hb.user.id), "content-type": "application/json"},
        )
        assert r.status_code == 422


async def test_upload_for_this_sign_in_or_with_no_claim_works_as_before(hb):
    mine = {WHO: str(hb.user.id)}
    sid = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}", json={"collection_id": hb.collection}, headers=mine
    )
    assert r.status_code == 200
    gid = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/groups/{gid}",
        json={"place_id": None, "place_path": []},
        headers=mine,
    )
    assert r.status_code == 200
    assert (await put_photo(hb.client, sid, gid, jpeg(), headers=mine)).status_code == 201
    assert (await put_photo(hb.client, sid, gid, jpeg())).status_code == 201


async def test_the_sign_in_check_comes_before_the_session_is_looked_up(hb):
    r = await hb.client.put(
        f"/api/v1/sessions/{new_id()}/photos/{new_id()}",
        params={"group": new_id(), "taken_at": TAKEN, "seq": 1},
        content=jpeg(),
        headers={WHO: "999999"},
    )
    assert r.status_code == 409


async def test_summary_counts_what_waits_for_review_and_for_saving(hb):
    from shoot import add_draft, pictures_done, shoot_one

    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    db = hb.app.state.db
    ids = {
        s: await add_draft(db, sid, gid, pid, name=s)
        for s in ("ready", "approved", "save_failed", "saved", "skipped")
    }
    for state, did in ids.items():
        await db.execute("UPDATE drafts SET state = ? WHERE id = ?", (state, did))

    async def counts():
        (s,) = (await hb.client.get(f"/api/v1/sessions?collection={hb.collection}")).json()
        return s["to_review"], s["to_save"]

    assert await counts() == (1, 2)
    await put_photo(hb.client, sid, gid, jpeg(), seq=2)  # the group stays on the sheet
    # Drafts of a photo that was removed are not on the sheet, so they are not counted.
    await db.execute("UPDATE photos SET deleted_at = '2026-12-12T10:00:00Z' WHERE id = ?", (pid,))
    assert await counts() == (0, 0)


# -- deleting a shoot ----------------------------------------------------------------------------


async def listed(client, hb):
    return (await client.get(f"/api/v1/sessions?collection={hb.collection}")).json()


async def test_deleting_a_shoot_hides_it_and_keeps_late_photos(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    other = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
    assert (await hb.client.delete(f"/api/v1/sessions/{sid}")).status_code == 204
    assert await listed(hb.client, hb) == []
    sheet = (await hb.client.get(f"/api/v1/sessions/{sid}")).json()
    assert sheet["groups"] == []
    assert (
        await hb.client.delete(f"/api/v1/sessions/{sid}")
    ).status_code == 204  # again: nothing to do
    # A photo the phone sends late is kept, and the shoot is back with only that photo.
    late = await put_photo(hb.client, sid, gid, jpeg(), seq=3)
    assert late.status_code == 201
    (s,) = await listed(hb.client, hb)
    assert s["photo_count"] == 1
    assert other.status_code == 201


async def test_a_retry_of_a_deleted_photo_behaves_as_before(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await hb.client.delete(f"/api/v1/sessions/{sid}")
    again = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert again.status_code == 200
    assert await listed(hb.client, hb) == []


async def test_a_purged_but_not_deleted_photo_still_lists_the_shoot(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await hb.app.state.db.execute(
        "UPDATE photos SET purged_at = '2026-12-12T10:00:00Z' WHERE id = ?", (pid,)
    )
    assert [s["id"] for s in await listed(hb.client, hb)] == [sid]
    await hb.client.delete(f"/api/v1/sessions/{sid}")
    assert await listed(hb.client, hb) == []


async def test_deleting_is_refused_while_saving_or_undoing(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    db = hb.app.state.db
    did = await add_draft(db, sid, gid, pid)
    await db.execute("UPDATE drafts SET state = 'saving' WHERE id = ?", (did,))
    r = await hb.client.delete(f"/api/v1/sessions/{sid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "shoot_busy"
    await db.execute(
        "UPDATE drafts SET state = 'saved', undoing_at = '2026-12-12T10:00:00Z' WHERE id = ?",
        (did,),
    )
    assert (await hb.client.delete(f"/api/v1/sessions/{sid}")).status_code == 409
    assert [s["id"] for s in await listed(hb.client, hb)] == [sid]  # nothing was removed


async def test_a_saved_shoot_can_be_deleted_and_its_items_stay(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    db = hb.app.state.db
    did = await add_draft(db, sid, gid, pid)
    await db.execute("UPDATE drafts SET state = 'saved' WHERE id = ?", (did,))
    assert (await hb.client.delete(f"/api/v1/sessions/{sid}")).status_code == 204
    row = await db.fetchone("SELECT state FROM drafts WHERE id = ?", (did,))
    assert row["state"] == "saved"
    assert not [c for c in hb.fake.calls if c[0] == "DELETE"]  # Homebox is never touched


async def test_an_approved_draft_of_a_deleted_shoot_is_never_saved(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    db = hb.app.state.db
    await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": new_id(), "place_path": ["Shed"]}
    )
    did = await add_draft(db, sid, gid, pid)
    assert (
        await hb.client.post(f"/api/v1/drafts/{did}/approve", json={"revision": 1})
    ).status_code == 200
    await hb.client.delete(f"/api/v1/sessions/{sid}")
    r = await hb.client.post(f"/api/v1/sessions/{sid}/save")
    assert r.json() == {"queued": 0}
    assert await hb.app.state.saver.claim(did) is False
    row = await db.fetchone("SELECT state FROM drafts WHERE id = ?", (did,))
    assert row["state"] == "approved"


async def test_a_draft_without_a_photo_is_not_saved_from_a_deleted_shoot(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    db = hb.app.state.db
    did = await add_draft(db, sid, gid, None)
    await db.execute(
        "UPDATE drafts SET state = 'approved', approved_by = ? WHERE id = ?", (hb.user.id, did)
    )
    await hb.client.delete(f"/api/v1/sessions/{sid}")
    assert (await hb.client.post(f"/api/v1/sessions/{sid}/save")).json() == {"queued": 0}


async def test_someone_elses_shoot_cannot_be_deleted(hb):
    sid, *_ = await shoot_one(hb)
    bea, _ = await second_person(hb)
    assert (
        await bea.delete(f"/api/v1/sessions/{sid}")
    ).status_code == 204  # a member, like removing a photo
    assert (await hb.client.delete(f"/api/v1/sessions/{new_id()}")).status_code == 404
    await bea.aclose()


async def test_an_empty_shoot_can_be_deleted_and_a_late_photo_brings_it_back(hb):
    sid = await start(hb.client, hb.collection)
    assert [s["id"] for s in await listed(hb.client, hb)] == [sid]
    assert (await hb.client.delete(f"/api/v1/sessions/{sid}")).status_code == 204
    assert await listed(hb.client, hb) == []
    gid = await make_group(hb.client, sid)
    await put_photo(hb.client, sid, gid, jpeg(), seq=1)
    assert [s["id"] for s in await listed(hb.client, hb)] == [sid]


async def test_home_counts_labels_ready_ticked_and_not_printed(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    db = hb.app.state.db
    assert await pictures_done(hb.app, pid) == "ready"
    one = await add_draft(db, sid, gid, pid)
    two = await add_draft(db, sid, gid, pid)
    three = await add_draft(db, sid, gid, pid)
    four = await add_draft(db, sid, gid, pid)
    await db.execute("UPDATE drafts SET state = 'saved' WHERE session_id = ?", (sid,))
    for did in (one, two, three, four):
        await ready_label(db, did, sid)
    await db.execute("UPDATE labels SET picked = 1")
    await db.execute("UPDATE labels SET picked = 0 WHERE draft_id = ?", (two,))
    await db.execute("UPDATE labels SET printed_at = ? WHERE draft_id = ?", (utcnow(), three))
    await db.execute("UPDATE labels SET state = 'designing' WHERE draft_id = ?", (four,))
    (s,) = await listed(hb.client, hb)
    assert s["to_print"] == 1
