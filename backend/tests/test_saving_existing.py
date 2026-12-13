"""Photos added to an item already in Homebox, tags made at save, and the sure re-check."""

import copy
import json

import pytest
import respx
from conftest import connect_other
from fake_homebox import new_id
from save_kit import KEYS, open_world
from shoot import shoot_one
from test_drafts_review import act, draft_row, seed
from test_saving import BOX, dies, kill_at, save

from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxNotFound
from whatsit.saving import NOT_SURE, QUANTITY_MOVED, TARGET_GONE, TARGET_UNSURE


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        yield w
        await w.close()


def stock(w, **kw) -> dict:
    """An item already in Homebox, with every field filled in."""
    item = {
        "id": new_id(), "name": "Hammer", "description": "Old.", "quantity": 3,
        "manufacturer": "Acme", "modelNumber": "H-1", "serialNumber": "SN-7", "notes": "Kept",
        "tags": [{"id": "t1", "name": "t1"}], "parent": {"id": w.place["id"]},
        "attachments": [], "archived": False, "createdAt": "2026-01-01T00:00:01Z",
    } | kw  # fmt: skip
    w.fake.items.setdefault(w.cid, {})[item["id"]] = item
    return item


async def aim(w, did, item_id, *, add=False):
    await w.db.execute(
        "UPDATE drafts SET target_id = ?, add_quantity = ? WHERE id = ?", (item_id, int(add), did)
    )


def without_photos(item):
    return json.dumps({k: v for k, v in item.items() if k != "attachments"}, sort_keys=True)


# -- photos onto an item that is there -----------------------------------------------------------


async def test_target_adds_photos_only(world):
    w = world
    (did,) = await w.seed(photos=2)
    item = stock(w)
    await aim(w, did, item["id"])
    before = without_photos(copy.deepcopy(item))
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "saved" and row["homebox_id"] == item["id"]
    assert without_photos(item) == before
    assert len(item["attachments"]) == 2
    assert w.fake.posts == [] and w.fake.puts == []
    assert set(await w.steps(did)) == {"target", "photo:p1-0", "photo:p1-1", "done"}


async def test_target_photos_not_primary(world):
    w = world
    (did,) = await w.seed(photos=2, box=BOX)
    item = stock(w)
    await aim(w, did, item["id"])
    await save(w)
    assert len(w.fake.uploads) == 3  # the crop and both whole photos
    assert {u["primary"] for u in w.fake.uploads} == {"false"}
    assert not any(a["primary"] for a in item["attachments"])


async def test_add_quantity_once_across_kills(world, monkeypatch):
    w = world
    (did,) = await w.seed()  # a quantity of 2
    item = stock(w)  # 3 there
    await aim(w, did, item["id"], add=True)
    undo = kill_at(monkeypatch, w, "update_item", "wrote")
    await dies(w)
    assert item["quantity"] == 5
    undo()
    await w.saver().drain()
    assert item["quantity"] == 5 and len(w.fake.puts) == 1
    assert (await w.draft(did))["state"] == "saved"
    assert (await w.steps(did))["quantity"] == "done"
    assert item["attachments"] and item["name"] == "Hammer" and item["notes"] == "Kept"


async def test_quantity_not_written_before_the_kill_is_written_once(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    item = stock(w)
    await aim(w, did, item["id"], add=True)
    undo = kill_at(monkeypatch, w, "update_item", "before")
    await dies(w)
    assert item["quantity"] == 3
    undo()
    await w.saver().drain()
    assert item["quantity"] == 5 and len(w.fake.puts) == 1


async def test_quantity_changed_elsewhere_is_not_added(world, monkeypatch):
    w = world
    (did,) = await w.seed(photos=2)
    item = stock(w)
    await aim(w, did, item["id"], add=True)
    undo = kill_at(monkeypatch, w, "update_item", "before")
    await dies(w)
    undo()
    item["quantity"] = 9  # someone else counted
    await w.saver().drain()
    row = await w.draft(did)
    assert row["state"] == "saved" and row["note"] == QUANTITY_MOVED
    assert len(item["attachments"]) == 2
    assert item["quantity"] == 9 and w.fake.puts == []
    assert (await w.steps(did))["quantity"] == "done"


async def test_a_404_after_a_done_step_keeps_the_steps(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    item = stock(w)
    await aim(w, did, item["id"], add=True)

    async def refuse(self, *a, **kw):
        raise HomeboxNotFound("nope")  # a key or permission 404, the item is still there

    real = HomeboxClient.attach_photo
    monkeypatch.setattr(HomeboxClient, "attach_photo", refuse)
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == TARGET_UNSURE
    assert (await w.steps(did))["quantity"] == "done" and item["quantity"] == 5
    monkeypatch.setattr(HomeboxClient, "attach_photo", real)
    await save(w)
    assert (await w.draft(did))["state"] == "saved"
    assert item["quantity"] == 5 and len(w.fake.puts) == 1 and len(item["attachments"]) == 1


async def test_deleted_target_fails_clearly(world):
    w = world
    (did,) = await w.seed()
    await aim(w, did, new_id())
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == TARGET_GONE
    assert await w.steps(did) == {}
    assert w.fake.posts == [] and w.fake.uploads == []


async def test_target_gone_after_the_first_step_also_fails_clearly(world):
    w = world
    (did,) = await w.seed(photos=2)
    item = stock(w)
    await aim(w, did, item["id"])

    async def delete():
        w.fake.items[w.cid].pop(item["id"], None)

    w.fake.after_write = delete
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == TARGET_GONE


# -- tags made at save ---------------------------------------------------------------------------


async def test_new_tag_created_once_across_retries(world, monkeypatch):
    w = world
    (did,) = await w.seed(new_tags=["Garden"])
    undo = kill_at(monkeypatch, w, "create_tag", "wrote")
    await dies(w)
    undo()
    await w.saver().drain()
    assert [t["name"] for t in w.fake.tag_posts] == ["Garden"]
    (made,) = w.fake.tags[w.cid]
    (item,) = w.items()
    assert [t["id"] for t in item["tags"]] == [made["id"]]
    assert (await w.draft(did))["state"] == "saved"
    assert (await w.steps(did))["tag:Garden"] == "done"


async def test_existing_tag_reused_not_created(world):
    w = world
    old = {"id": new_id(), "name": "garden"}
    w.fake.tags[w.cid] = [old]
    await w.seed(new_tags=["Garden"])
    await save(w)
    assert w.fake.tag_posts == []
    assert w.fake.posts[0]["tagIds"] == [old["id"]]


async def test_new_tag_joins_the_update_too(world):
    w = world
    (did,) = await w.seed(new_tags=["Garden"])
    await save(w)
    await w.db.execute("DELETE FROM save_steps WHERE draft_id = ? AND step = 'update'", (did,))
    await w.db.execute("UPDATE drafts SET state = 'saving' WHERE id = ?", (did,))
    await w.saver().drain()
    (made,) = w.fake.tags[w.cid]
    assert [t["id"] for t in w.items()[0]["tags"]] == [made["id"]]


async def test_creating_a_tag_clears_the_cached_tag_list(world):
    w = world
    await w.db.execute(
        "INSERT INTO collection_tags (collection_id, tags, fetched_at) VALUES (?, '[]', ?)",
        (w.cid, "2026-12-12T00:00:00Z"),
    )
    await w.seed(new_tags=["Garden"])
    await save(w)
    assert (
        await w.db.fetchone("SELECT 1 FROM collection_tags WHERE collection_id = ?", (w.cid,))
        is None
    )


# -- sure drafts are looked at again -------------------------------------------------------------


async def sure(w, did):
    await w.db.execute(
        "UPDATE drafts SET approved_how = 'sure', checks = '[]', checked_rev = revision "
        "WHERE id = ?",
        (did,),
    )


async def test_sure_draft_rechecked_at_save(world):
    w = world
    (did,) = await w.seed()
    await sure(w, did)
    stock(w)  # the same serial turned up in Homebox after approval
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "ready" and row["problem"] == NOT_SURE
    assert row["approved_by"] is None and row["approved_how"] is None
    assert "duplicate" in json.loads(row["checks"])
    assert w.fake.posts == [] and w.items()[0]["attachments"] == []


async def test_sure_draft_with_no_match_saves(world):
    w = world
    (did,) = await w.seed()
    await sure(w, did)
    await save(w)
    assert (await w.draft(did))["state"] == "saved" and len(w.fake.posts) == 1


# -- the routes ----------------------------------------------------------------------------------


async def test_target_route_404_for_missing_item(hb):
    _, _, _, did = await seed(hb)
    r = await hb.client.post(
        f"/api/v1/drafts/{did}/target",
        json={"revision": 1, "item_id": new_id(), "add_quantity": False},
    )
    assert r.status_code == 404 and r.json()["error"]["code"] == "target_gone"
    assert (await draft_row(hb, did))["target_id"] is None


async def test_target_route_aims_clears_duplicate_and_needs_no_place(hb):
    _, _, _, did = await seed(hb, place=False, checks=["duplicate"])
    item_id = new_id()
    hb.fake.items.setdefault(hb.collection, {})[item_id] = {"id": item_id, "name": "Hammer"}
    await hb.app.state.db.execute(
        'UPDATE drafts SET duplicates = \'[{"kind": "homebox", "id": "x", "name": "H", '
        '"why": "name", "url": null}]\' WHERE id = ?',
        (did,),
    )
    r = await hb.client.post(
        f"/api/v1/drafts/{did}/target",
        json={"revision": 1, "item_id": item_id, "add_quantity": True},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["target_id"], body["add_quantity"], body["sure"]) == (item_id, True, False)
    assert body["target_name"] == "Hammer"
    assert body["checks"] == [] and body["duplicates"] == [] and body["revision"] == 2
    r = await act(hb, did, "approve", 2)
    assert r.status_code == 200 and r.json()["state"] == "approved"  # no place needed


async def test_target_route_clears_with_null(hb):
    _, _, _, did = await seed(hb)
    item_id = new_id()
    hb.fake.items.setdefault(hb.collection, {})[item_id] = {"id": item_id, "name": "Hammer"}
    url = f"/api/v1/drafts/{did}/target"
    r = await hb.client.post(url, json={"revision": 1, "item_id": item_id, "add_quantity": True})
    r = await hb.client.post(url, json={"revision": 2, "item_id": None, "add_quantity": True})
    assert r.status_code == 200
    assert (r.json()["target_id"], r.json()["add_quantity"]) == (None, False)
    assert r.json()["target_name"] is None


async def test_items_search_is_member_only(hb):
    sid, _, _, _ = await shoot_one(hb)
    item_id = new_id()
    hb.fake.items.setdefault(hb.collection, {})[item_id] = {
        "id": item_id, "name": "Claw hammer", "archived": False,
        "createdAt": "2026-01-01T00:00:01Z", "parent": {"id": new_id(), "name": "Shed"},
    }  # fmt: skip
    r = await hb.client.get(f"/api/v1/sessions/{sid}/items", params={"q": "hammer"})
    assert r.status_code == 200
    (hit,) = r.json()
    assert (hit["id"], hit["name"], hit["place"]) == (item_id, "Claw hammer", "Shed")
    outsider, _ = await connect_other(hb, "bea-key-0002", "Elsewhere")
    r = await outsider.get(f"/api/v1/sessions/{sid}/items", params={"q": "hammer"})
    assert r.status_code == 404
    await outsider.aclose()


def test_new_messages_are_exact():
    assert TARGET_GONE == "That item isn't in Homebox any more. Choose again or save as new."
    assert NOT_SURE == "This is no longer sure. Look at it again."


# -- a target change is refused once saving has begun --------------------------------------------


async def retarget(w, did, item_id, add=False):
    from fake_homebox import HB
    from save_kit import KEYS

    from whatsit import drafts
    from whatsit.homebox_client import HomeboxClient
    from whatsit.sessions import find_draft

    draft = await find_draft(w.db, did)
    client = HomeboxClient(HB, KEYS["Alex"], w.cid)
    return await drafts.set_target(w.db, client, draft, draft.revision, item_id, add)


async def failed(w, did, *steps):
    await w.db.execute("UPDATE drafts SET state = 'save_failed' WHERE id = ?", (did,))
    for step in steps:
        await w.db.execute(
            "INSERT INTO save_steps (draft_id, step, marker, outcome, started_at) "
            "VALUES (?, ?, 'm', 'started', '2026-12-12T00:00:00Z')",
            (did, step),
        )


async def test_started_create_blocks_retarget_and_keeps_its_marker(world):
    w = world
    (did,) = await w.seed()
    item = stock(w)
    await failed(w, did, "create")
    with pytest.raises(ApiError) as caught:
        await retarget(w, did, item["id"])
    assert caught.value.status == 409 and caught.value.code == "draft_locked"
    assert "create" in await w.steps(did)
    assert (await w.draft(did))["target_id"] is None


async def test_retarget_after_quantity_or_photo_step_is_refused(world):
    w = world
    (did,) = await w.seed()
    a, b = stock(w), stock(w)
    await aim(w, did, a["id"], add=True)
    await failed(w, did, "target", "quantity", "photo:p1-0")
    for other in (b["id"], None):
        with pytest.raises(ApiError) as caught:
            await retarget(w, did, other, add=True)
        assert caught.value.code == "draft_locked"
    assert set(await w.steps(did)) == {"target", "quantity", "photo:p1-0"}
    assert (await w.draft(did))["target_id"] == a["id"]


async def test_add_quantity_alone_may_change_before_any_quantity_step(world):
    w = world
    (did,) = await w.seed()
    item = stock(w)
    await aim(w, did, item["id"])
    await failed(w, did, "target")
    made = await retarget(w, did, item["id"], add=True)
    assert made.add_quantity is True and made.target_id == item["id"]
    assert "target" in await w.steps(did)


async def test_forbidden_save_clears_how_it_was_approved(world):
    w = world
    (did,) = await w.seed()
    await w.db.execute("UPDATE drafts SET approved_how = 'sure' WHERE id = ?", (did,))

    async def lose_access():
        w.fake.keys[KEYS["Alex"]] = []

    w.fake.after_write = lose_access
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["approved_by"] is None
    assert row["approved_how"] is None


# -- custom fields added by name -----------------------------------------------------------------


def test_new_fields_capped_at_10_and_255():
    from types import SimpleNamespace

    from whatsit.saving import MAX_FIELD_VALUE, MAX_NEW_FIELDS, Saver

    assert (MAX_NEW_FIELDS, MAX_FIELD_VALUE) == (10, 255)
    job = SimpleNamespace(value={"custom": {f"F{i}": "x" * 300 for i in range(12)}})
    added = Saver._new_fields(job, {"fields": []})
    assert len(added) == 10 and all(len(f["textValue"]) == 255 for f in added)


def test_new_fields_skip_existing_and_empty():
    from types import SimpleNamespace

    from whatsit.saving import Saver

    job = SimpleNamespace(
        value={"custom": {"Colour": "red", " voltage ": "9 V", "Empty": "", "New": "1"}}
    )
    have = {"fields": [{"name": "colour", "textValue": "blue"}, {"name": "Voltage"}]}
    assert Saver._new_fields(job, have) == [{"name": "New", "type": "text", "textValue": "1"}]
