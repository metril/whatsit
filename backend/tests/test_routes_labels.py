"""The labels routes: list, make, adjust, retry, preview, tick, tapes."""

from conftest import connect_other
from fake_labelmaker import PNG
from label_kit import KEY, connect_labelmaker, own_jobs, ready_label, saved_item
from shoot import new_id, start

LABEL_ROUTES = (
    ("GET", "/api/v1/sessions/{sid}/labels", None),
    ("POST", "/api/v1/sessions/{sid}/labels", {}),
    ("POST", "/api/v1/labels/{lid}/adjust", {"revision": 1, "words": "bigger"}),
    ("POST", "/api/v1/labels/{lid}/retry", {"revision": 1}),
    ("GET", "/api/v1/labels/{lid}/preview", None),
    ("PUT", "/api/v1/labels/{lid}/pick", {"revision": 1, "on": True}),
)


async def make(hb, sid):
    r = await hb.client.post(f"/api/v1/sessions/{sid}/labels", json={})
    assert r.status_code == 202, r.text
    return r.json()


async def listed(hb, sid):
    r = await hb.client.get(f"/api/v1/sessions/{sid}/labels")
    assert r.status_code == 200, r.text
    return r.json()


async def test_open_labels_designs_saved_items_only(hb):
    await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    ready = await saved_item(hb, sid, "Hammer")
    await saved_item(hb, sid, "Gone", undone=True)
    aimed = await saved_item(hb, sid, "Photos only", target=new_id())
    first = await make(hb, sid)
    assert {x["draft_id"]: x["state"] for x in first["labels"]} == {
        ready: "designing", aimed: "waiting"
    }  # fmt: skip
    await jobs.drain()
    body = await listed(hb, sid)
    by = {x["draft_id"]: x for x in body["labels"]}
    assert set(by) == {ready, aimed}
    assert by[ready]["state"] == "ready" and by[ready]["picked"] is True
    assert by[aimed]["state"] == "waiting" and by[aimed]["picked"] is False
    assert by[ready]["name"] == "Hammer" and by[ready]["kind"] == "name_qr"
    assert by[ready]["stale"] is False and body["ready"] is True
    assert body["tape"] == {"width_mm": 12.0, "family": "tze"} and body["prints"] == []
    assert ai.calls == 1


async def test_no_labelmaker_spends_nothing(hb):
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    await saved_item(hb, sid)
    r = await hb.client.post(f"/api/v1/sessions/{sid}/labels", json={})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "labelmaker_off")
    await jobs.drain()
    assert ai.calls == 0
    body = await listed(hb, sid)
    assert body["ready"] is False and body["labels"] == []
    assert await hb.app.state.db.fetchall("SELECT id FROM jobs") == []


async def test_labels_listed_in_shot_order(hb):
    await connect_labelmaker(hb)
    jobs, _ = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    order = []
    for name in ("One", "Two", "Three"):
        order.append(await saved_item(hb, sid, name))
    # the rows are made in the order the drafts were made, not the order they were shot
    for n, did in enumerate(reversed(order)):
        await hb.app.state.db.execute(
            "UPDATE drafts SET created_at = ? WHERE id = ?", (f"2026-12-12T10:00:0{n}Z", did)
        )
    await make(hb, sid)
    await jobs.drain()
    assert [x["draft_id"] for x in (await listed(hb, sid))["labels"]] == order


async def test_preview_png_served(hb):
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid)
    r = await hb.client.get(f"/api/v1/labels/{lid}/preview")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content == PNG
    waiting = await saved_item(hb, sid, "Other", target=new_id())
    await hb.app.state.db.execute(
        "INSERT INTO labels (id, draft_id, session_id, state, picked, created_at) "
        "VALUES (?, ?, ?, 'waiting', 0, '2026-12-12T10:00:00Z')",
        (lid2 := new_id(), waiting, sid),
    )
    assert (await hb.client.get(f"/api/v1/labels/{lid2}/preview")).status_code == 404


async def test_adjust_busy_while_designing(hb):
    await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    (label,) = (await make(hb, sid))["labels"]
    r = await hb.client.post(
        f"/api/v1/labels/{label['id']}/adjust", json={"revision": label["revision"], "words": "x"}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (409, "busy")
    await jobs.drain()
    (label,) = (await listed(hb, sid))["labels"]
    r = await hb.client.post(
        f"/api/v1/labels/{label['id']}/adjust",
        json={"revision": label["revision"], "words": "drop the id"},
    )
    assert r.status_code == 202 and r.json()["state"] == "designing"
    r = await hb.client.post(
        f"/api/v1/labels/{label['id']}/adjust", json={"revision": label["revision"], "words": "y"}
    )
    assert r.status_code == 409
    assert did == label["draft_id"]


async def test_stale_revision_refused(hb):
    await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid)
    for method, path, body in (
        ("POST", f"/api/v1/labels/{lid}/adjust", {"revision": 7, "words": "x"}),
        ("POST", f"/api/v1/labels/{lid}/retry", {"revision": 7}),
        ("PUT", f"/api/v1/labels/{lid}/pick", {"revision": 7, "on": False}),
    ):
        r = await hb.client.request(method, path, json=body)
        assert r.status_code == 409, (path, r.text)
    row = await hb.app.state.db.fetchone("SELECT picked, state FROM labels WHERE id = ?", (lid,))
    assert (row["picked"], row["state"]) == (1, "ready")
    r = await hb.client.put(f"/api/v1/labels/{lid}/pick", json={"revision": 1, "on": False})
    assert r.status_code == 200 and r.json()["picked"] is False


async def test_pick_on_waiting_queues_its_design(hb):
    await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    await saved_item(hb, sid, target=new_id())
    (label,) = (await make(hb, sid))["labels"]
    assert label["state"] == "waiting" and ai.calls == 0
    r = await hb.client.put(
        f"/api/v1/labels/{label['id']}/pick", json={"revision": label["revision"], "on": True}
    )
    assert r.status_code == 200 and r.json()["state"] == "designing" and r.json()["picked"]
    await jobs.drain()
    assert (await listed(hb, sid))["labels"][0]["state"] == "ready" and ai.calls == 1


async def test_retry_designs_a_failed_label_again(hb):
    await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid)
    await hb.app.state.db.execute(
        "UPDATE labels SET state = 'failed', problem = 'Try again.' WHERE id = ?", (lid,)
    )
    r = await hb.client.post(f"/api/v1/labels/{lid}/retry", json={"revision": 1})
    assert r.status_code == 202 and r.json()["state"] == "designing"
    await jobs.drain()
    assert (await listed(hb, sid))["labels"][0]["state"] == "ready" and ai.calls == 1


async def test_a_label_for_another_tape_is_stale_and_fitted_on_open(hb):
    lm = await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid, tape={"width_mm": 24.0, "family": "tze"})
    seen = (await listed(hb, sid))["labels"][0]
    assert seen["stale"] is True  # listing alone changes nothing
    await make(hb, sid)
    seen = (await listed(hb, sid))["labels"][0]
    assert seen["id"] == lid and seen["stale"] is False and ai.calls == 0
    assert lm.previews[-1]["definition"]["tape"] == {"width_mm": 12.0, "family": "tze"}


async def test_key_never_in_any_label_response(hb):
    lm = await connect_labelmaker(hb)
    jobs, _ = await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid)
    seen = []
    for method, path, body in LABEL_ROUTES:
        r = await hb.client.request(method, path.format(sid=sid, lid=lid), json=body)
        seen.append(r.text + str(r.headers))
    await jobs.drain()
    lm.forced = __import__("httpx").ConnectError("boom")
    await hb.app.state.db.execute("UPDATE labels SET state = 'failed' WHERE id = ?", (lid,))
    for method, path, body in LABEL_ROUTES:
        r = await hb.client.request(method, path.format(sid=sid, lid=lid), json=body)
        seen.append(r.text + str(r.headers))
    seen.append((await listed(hb, sid)).__repr__())
    assert KEY not in "".join(seen)


async def test_tape_setting_checked_against_labelmaker(hb):
    admin, _ = await connect_other(hb, "bea-key-0002")
    put = lambda body: admin.put("/api/v1/settings", json=body)  # noqa: E731
    r = await put({"label_tape": {"width_mm": 12, "family": "tze"}})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "labelmaker_off")
    assert (await admin.get("/api/v1/labelmaker/tapes")).status_code == 422
    lm = await connect_labelmaker(hb)
    assert (await admin.get("/api/v1/settings")).json()["label_tape"] == {
        "width_mm": 12.0, "family": "tze"
    }  # fmt: skip
    r = await put({"label_tape": {"width_mm": 24, "family": "tze"}})
    assert r.status_code == 422
    lm.tape_list.append({"nominal_mm": 24, "family": "tze", "print_dots": 128})
    r = await put({"label_tape": {"width_mm": 24, "family": "tze"}})
    assert r.status_code == 200 and r.json()["label_tape"] == {"width_mm": 24.0, "family": "tze"}
    assert hb.app.state.settings.get().label_tape == {"width_mm": 24.0, "family": "tze"}
    tapes = (await admin.get("/api/v1/labelmaker/tapes")).json()
    assert tapes == [{"width_mm": 12.0, "family": "tze"}, {"width_mm": 24.0, "family": "tze"}]
    assert (await hb.client.get("/api/v1/labelmaker/tapes")).status_code == 403
    r = await put({"label_tape": None})
    assert r.status_code == 200 and r.json()["label_tape"] == {"width_mm": 12.0, "family": "tze"}
    assert (await put({"label_tape": {"width_mm": 12, "family": "x"}})).status_code == 422
    lm.forced = __import__("httpx").ConnectError("boom")
    r = await put({"label_tape": {"width_mm": 12, "family": "tze"}})
    assert r.status_code == 502 and KEY not in r.text
    await admin.aclose()


async def test_outsider_gets_404_on_every_label_route(hb):
    await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid)
    outsider, _ = await connect_other(hb, "bea-key-0003")
    for method, path, body in LABEL_ROUTES:
        answers = []
        for ids in ({"sid": sid, "lid": lid}, {"sid": new_id(), "lid": new_id()}):
            r = await outsider.request(method, path.format(**ids), json=body)
            answers.append((r.status_code, r.json()))
        assert answers[0] == answers[1] and answers[0][0] == 404, (method, path, answers)
        r = await hb.client.request(method, path.format(sid=sid, lid=lid), json=body)
        assert r.status_code in (200, 202, 409), (method, path, r.status_code)
    await outsider.aclose()


async def test_hidden_labels_change_nothing(hb):
    from pictures import jpeg
    from shoot import pictures_done, put_photo

    await connect_labelmaker(hb)
    jobs, ai = await own_jobs(hb)
    db = hb.app.state.db
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    pid = new_id()
    gid = (await db.fetchone("SELECT group_id FROM drafts WHERE id = ?", (did,)))["group_id"]
    assert (await put_photo(hb.client, sid, gid, jpeg(), pid=pid)).status_code == 201
    assert await pictures_done(hb.app, pid) == "ready"
    await db.execute("UPDATE drafts SET photo_id = ? WHERE id = ?", (pid, did))
    lid = await ready_label(db, did, sid)
    await db.execute("UPDATE labels SET state = 'failed' WHERE id = ?", (lid,))
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code in (200, 204)
    before = await db.fetchone("SELECT * FROM labels WHERE id = ?", (lid,))
    for method, path, body in LABEL_ROUTES[2:]:
        r = await hb.client.request(method, path.format(sid=sid, lid=lid), json=body)
        assert r.status_code == 404, (path, r.status_code)
    await jobs.drain()
    assert dict(await db.fetchone("SELECT * FROM labels WHERE id = ?", (lid,))) == dict(before)
    assert await db.fetchall("SELECT id FROM jobs WHERE kind = 'label'") == []
    assert ai.calls == 0


async def test_unreachable_labelmaker_leaves_a_stale_label_as_it_was(hb):
    lm = await connect_labelmaker(hb)
    await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid)
    lid = await ready_label(hb.app.state.db, did, sid, tape={"width_mm": 24.0, "family": "tze"})
    lm.forced = __import__("httpx").ConnectError("boom")
    await make(hb, sid)
    seen = (await listed(hb, sid))["labels"][0]
    assert (seen["id"], seen["state"], seen["stale"], seen["problem"]) == (lid, "ready", True, None)


async def test_tape_checked_against_the_labelmaker_given_in_the_same_request(hb):
    admin, _ = await connect_other(hb, "bea-key-0004")
    await connect_labelmaker(hb)
    await hb.app.state.settings.update({"labelmaker_url": None})  # not set up when the PUT starts
    r = await admin.put("/api/v1/settings", json={
        "labelmaker_url": "https://labels.example.com", "labelmaker_key": KEY,
        "label_tape": {"width_mm": 12, "family": "tze"}})  # fmt: skip
    assert r.status_code == 200 and r.json()["label_tape"]["width_mm"] == 12.0
    await admin.aclose()


async def test_new_labelmaker_address_never_gets_the_saved_key(hb):
    import httpx

    admin, _ = await connect_other(hb, "bea-key-0003")
    await connect_labelmaker(hb)
    seen: list[httpx.Request] = []
    hb.fake.mock.route(host="other.example.com").mock(
        side_effect=lambda request: seen.append(request) or httpx.Response(200, json=[])
    )
    r = await admin.put(
        "/api/v1/settings",
        json={
            "labelmaker_url": "https://other.example.com",
            "label_tape": {"width_mm": 12, "family": "tze"},
        },
    )
    assert (r.status_code, r.json()["error"]["code"]) == (422, "labelmaker_off")
    assert seen == []
    await admin.aclose()


async def old_item(hb, sid):
    """A saved draft aimed at an item Homebox already has, with no asset id noted: (draft, item)."""
    from whatsit.homebox_client import NewItem

    did = await saved_item(hb, sid, target=new_id())
    client = await hb.app.state.memberships.client(hb.user, hb.collection)
    place = hb.fake.place("Shed")
    hb.fake.trees[hb.collection].append(place)
    item_id = await client.create_item(NewItem("Old", "", 1, place["id"], "", "", []))
    await hb.app.state.db.execute(
        "UPDATE drafts SET homebox_id = ?, asset_id = NULL WHERE id = ?", (item_id, did)
    )
    return did, item_id


def item_reads(hb, item_id):
    return [c for c in hb.fake.calls if c[0] == "GET" and item_id in c[1]]


async def noted(hb, did):
    row = await hb.app.state.db.fetchone("SELECT asset_id FROM drafts WHERE id = ?", (did,))
    return row["asset_id"]


async def test_opening_labels_reads_an_old_items_asset_id_once(hb):
    await connect_labelmaker(hb)
    await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did, item_id = await old_item(hb, sid)
    await make(hb, sid)
    assert await noted(hb, did) not in (None, "") and len(item_reads(hb, item_id)) == 1
    await make(hb, sid)
    assert len(item_reads(hb, item_id)) == 1


async def test_ticking_a_waiting_label_reads_its_asset_id(hb):
    await connect_labelmaker(hb)
    await own_jobs(hb)
    sid = await start(hb.client, hb.collection)
    did, item_id = await old_item(hb, sid)
    (label,) = (await make(hb, sid))["labels"]
    await hb.app.state.db.execute("UPDATE drafts SET asset_id = NULL WHERE id = ?", (did,))
    hb.fake.calls.clear()
    r = await hb.client.put(
        f"/api/v1/labels/{label['id']}/pick", json={"revision": label["revision"], "on": True}
    )
    assert r.status_code == 200, r.text
    assert await noted(hb, did) not in (None, "") and len(item_reads(hb, item_id)) == 1
