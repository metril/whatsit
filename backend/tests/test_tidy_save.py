"""Approve and undo: only what was ticked reaches Homebox, and a person can take it back."""

import ast
import asyncio
from pathlib import Path

import pytest
from conftest import age_memberships
from fake_homebox import new_id
from shoot import second_person
from test_routes_tidy import item_url, make, revision
from test_tidy_pick import put

import whatsit
from whatsit.tidy.save import Ticked, sure_ticks, tidy_changes

SRC = Path(whatsit.__file__).parent
NAME = {"value": "Cordless drill", "reason": "", "sure": True}
DESC = {"value": "Steel head.", "reason": "", "sure": True}


def body(rev=1, rid="r1", **kw):
    return {"revision": rev, "request_id": rid, **kw}


async def approve(hb, tid, iid, **kw):
    return await hb.client.post(item_url(tid, iid, "/approve"), json=body(**kw))


def stored(hb, item):
    return hb.fake.items[hb.collection][item]


async def row(hb, iid):
    return await hb.app.state.db.fetchone("SELECT * FROM tidy_items WHERE id = ?", (iid,))


def tag(hb, name):
    made = {"id": new_id(), "name": name}
    hb.fake.tags.setdefault(hb.collection, []).append(made)
    return made["id"]


async def test_only_ticked_fields_written(hb):
    item = put(hb, "IMG_1", description="Old")
    tid, iid = await make(hb, item, fields={"name": NAME, "description": DESC})
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 200 and r.json()["state"] == "saved" and r.json()["applied"] == ["name"]
    assert stored(hb, item)["name"] == "Cordless drill"
    assert stored(hb, item)["description"] == "Old"
    assert len(hb.fake.puts) == 1


async def test_put_keeps_everything_and_moves_parent(hb):
    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    other = tag(hb, "keep")
    item = put(
        hb, "IMG_1", parent={"id": shed["id"]}, locationId=shed["id"], attachments=[{"id": "a1"}],
        fields=[{"name": "Colour", "type": "text", "textValue": "red"}], tags=[{"id": other}],
        quantity=3,
    )  # fmt: skip
    tid, iid = await make(
        hb, item, fields={"name": NAME}, place={"id": bench["id"], "reason": "tools"}
    )
    assert (await approve(hb, tid, iid, fields=["name"])).status_code == 200
    sent = hb.fake.puts[-1]
    assert sent["parentId"] == shed["id"] and sent["locationId"] == shed["id"]  # place kept
    assert sent["quantity"] == 3 and sent["fields"][0]["textValue"] == "red"
    assert sent["tagIds"] == [other]
    tid, iid = await make(hb, item, fields={}, place={"id": bench["id"], "reason": "tools"})
    await hb.app.state.db.execute(
        "UPDATE tidy_items SET state = 'saved' WHERE item_id = ?", (item,)
    )
    tid, iid = await make(hb, item, place={"id": bench["id"], "reason": "tools"})
    assert (await approve(hb, tid, iid, place=True)).status_code == 200
    sent = hb.fake.puts[-1]
    assert sent["parentId"] == bench["id"] and sent["locationId"] == bench["id"]
    assert stored(hb, item)["parent"]["id"] == bench["id"] and sent["quantity"] == 3


async def test_place_moves_without_location_id_when_homebox_has_none(hb):
    """0.27.1 items carry `parent`, not `locationId`: it is never invented."""
    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    item = put(hb, "Drill", parent={"id": shed["id"]})
    tid, iid = await make(hb, item, place={"id": bench["id"], "reason": ""})
    assert (await approve(hb, tid, iid, place=True)).status_code == 200
    assert "locationId" not in hb.fake.puts[-1] and hb.fake.puts[-1]["parentId"] == bench["id"]


async def test_tags_added_never_removed(hb):
    mine, new = tag(hb, "mine"), tag(hb, "tools")
    item = put(hb, "Drill", tags=[{"id": mine, "name": "mine"}])
    tags = [{"id": new, "name": "tools", "new": False, "sure": True}]
    tid, iid = await make(hb, item, tags=tags)
    assert (await approve(hb, tid, iid, tags=["tools"])).status_code == 200
    assert {t["id"] for t in stored(hb, item)["tags"]} == {mine, new}
    assert (await row(hb, iid))["applied"] == '["tags"]'


async def test_new_tag_created_only_when_ticked(hb):
    item = put(hb, "Drill")
    tags = [{"id": None, "name": "Power tools", "new": True, "sure": True}]
    tid, iid = await make(hb, item, fields={"name": NAME}, tags=tags)
    assert (await approve(hb, tid, iid, fields=["name"])).status_code == 200
    assert hb.fake.tag_posts == [] and stored(hb, item)["tags"] == []
    tid, iid = await make(hb, item, tags=tags)
    await hb.app.state.db.execute(
        "UPDATE tidy_items SET state = 'saved' WHERE item_id = ?", (item,)
    )
    tid, iid = await make(hb, item, tags=tags)
    assert (await approve(hb, tid, iid, tags=["Power tools"])).status_code == 200
    assert hb.fake.tag_posts == [{"name": "Power tools"}]
    assert [t["id"] for t in stored(hb, item)["tags"]] == [hb.fake.tags[hb.collection][0]["id"]]


async def test_existing_tag_by_name_not_created_twice(hb):
    """A name cut off the list earlier is still "new" in the suggestion; the tag is found first."""
    have = tag(hb, "  Power   TOOLS ")
    item = put(hb, "Drill")
    tags = [{"id": None, "name": "power tools", "new": True, "sure": True}]
    tid, iid = await make(hb, item, tags=tags)
    assert (await approve(hb, tid, iid, tags=["power tools"])).status_code == 200
    assert hb.fake.tag_posts == []
    assert [t["id"] for t in stored(hb, item)["tags"]] == [have]


async def test_changed_ticked_field_refused(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    stored(hb, item)["name"] = "Edited"
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale"
    assert hb.fake.puts == [] and stored(hb, item)["name"] == "Edited"
    assert (await row(hb, iid))["state"] == "ready"  # can be looked at again
    assert await revision(hb, iid) == 3  # never back to a number a client may still hold


async def test_changed_ticked_place_refused(hb):
    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    item = put(hb, "Drill", parent={"id": shed["id"]})
    tid, iid = await make(hb, item, place={"id": bench["id"], "reason": ""})
    stored(hb, item)["parent"] = {"id": bench["id"]}
    r = await approve(hb, tid, iid, place=True)
    assert r.status_code == 409 and hb.fake.puts == []


async def test_changed_unticked_field_kept(hb):
    item = put(hb, "IMG_1", description="Old")
    tid, iid = await make(hb, item, fields={"name": NAME, "description": DESC})
    stored(hb, item)["description"] = "Edited"
    assert (await approve(hb, tid, iid, fields=["name"])).status_code == 200
    assert (
        stored(hb, item)["description"] == "Edited" and hb.fake.puts[-1]["description"] == "Edited"
    )


async def test_deleted_item_gone(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    del hb.fake.items[hb.collection][item]
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "gone"
    assert (await row(hb, iid))["state"] == "gone" and hb.fake.puts == []


async def test_same_request_id_writes_once(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    answers = await asyncio.gather(*(approve(hb, tid, iid, fields=["name"]) for _ in range(5)))
    assert {a.status_code for a in answers} == {200} and len(hb.fake.puts) == 1
    again = await approve(hb, tid, iid, fields=["name"])  # a retry after the answer was lost
    assert again.status_code == 200 and len(hb.fake.puts) == 1
    other = await approve(hb, tid, iid, rid="r2", rev=3, fields=["name"])
    assert other.status_code == 409 and len(hb.fake.puts) == 1


async def test_ai_moving_to_ready_without_revision_cannot_be_approved_early(hb):
    """The AI finishing leaves the revision alone, so approve checks state and revision together."""
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME}, state="queued")
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_changeable"
    assert hb.fake.puts == []


async def test_stale_revision_refused(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    r = await approve(hb, tid, iid, rev=9, fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale" and hb.fake.puts == []


async def test_nothing_ticked_422(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    r = await approve(hb, tid, iid)
    assert r.status_code == 422 and r.json()["error"]["code"] == "nothing_ticked"
    assert await revision(hb, iid) == 1 and hb.fake.puts == []


async def test_not_suggested_is_refused(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    assert (await approve(hb, tid, iid, rev=1, fields=["notes"])).status_code == 422
    assert (await approve(hb, tid, iid, rev=3, place=True)).status_code == 422
    assert (await approve(hb, tid, iid, rev=5, tags=["nope"])).status_code == 422
    assert hb.fake.puts == [] and (await row(hb, iid))["state"] == "ready"


async def test_no_longer_member_cannot_approve(hb):
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    hb.fake.keys[hb.key] = []  # Homebox no longer lists the collection for this key
    await age_memberships(hb.app, 9999)
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 404 and hb.fake.puts == []


async def test_other_person_gets_404(hb):
    item = put(hb, "IMG_1")
    bea, _ = await second_person(hb)
    tid, iid = await make(hb, item, fields={"name": NAME})
    r = await bea.post(item_url(tid, iid, "/approve"), json=body(fields=["name"]))
    assert r.status_code == 404 and hb.fake.puts == []
    r = await bea.post(item_url(tid, iid, "/undo"), json={"revision": 1})
    assert r.status_code == 404
    assert (await bea.post(f"/api/v1/tidies/{tid}/approve-sure")).status_code == 404
    await bea.aclose()


async def test_approve_sure_only_fills_empty_and_existing_tags(hb):
    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    known = tag(hb, "tools")
    item = put(hb, "Old name", description="", parent={"id": shed["id"]}, notes="")
    fields = {
        "name": NAME,  # filled: never replaced
        "description": DESC,  # empty and sure: filled
        "notes": {"value": "Maybe.", "reason": "", "sure": False},  # not sure
    }
    tags = [
        {"id": known, "name": "tools", "new": False, "sure": True},
        {"id": None, "name": "Fresh", "new": True, "sure": True},
    ]
    tid, iid = await make(
        hb, item, fields=fields, tags=tags, place={"id": bench["id"], "reason": ""}
    )
    r = await hb.client.post(f"/api/v1/tidies/{tid}/approve-sure")
    assert r.status_code == 200 and r.json() == {"approved": 1, "left": 0}
    got = stored(hb, item)
    assert got["name"] == "Old name" and got["description"] == "Steel head." and got["notes"] == ""
    assert [t["id"] for t in got["tags"]] == [known] and hb.fake.tag_posts == []
    assert got["parent"]["id"] == shed["id"]
    assert (await row(hb, iid))["applied"] == '["description", "tags"]'


async def test_approve_sure_leaves_items_with_nothing_sure(hb):
    item = put(hb, "Old name")
    tid, iid = await make(hb, item, fields={"name": NAME})
    r = await hb.client.post(f"/api/v1/tidies/{tid}/approve-sure")
    assert r.json() == {"approved": 0, "left": 1} and hb.fake.puts == []


async def test_sure_mode_refuses_what_it_must_not_do_even_if_ticked(hb, monkeypatch):
    """The code, not the list of ticks, keeps "tick all sure" to fills: a bad tick is refused."""
    from whatsit.schemas import ApproveIn
    from whatsit.tidy import save

    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    item = put(hb, "Old name", parent={"id": shed["id"]})
    tags = [{"id": None, "name": "Fresh", "new": True, "sure": True}]
    tid, iid = await make(
        hb, item, fields={"name": NAME}, tags=tags, place={"id": bench["id"], "reason": ""}
    )
    state = hb.app.state
    for bad in ({"fields": ["name"]}, {"tags": ["Fresh"]}, {"place": True}):
        b = ApproveIn(**body(**bad))
        with pytest.raises(Exception, match="changed|stale|reload|Reload"):
            await save.approve(state, hb.user, tid, iid, b, only_fills=True)
        assert (await row(hb, iid))["state"] == "ready"
    assert hb.fake.puts == [] and hb.fake.tag_posts == []


def test_sure_ticks_table():
    from whatsit.schemas import TagPick, TidyItem, TidySuggestion

    def s(field, *, sure=True, fills=True, changed=False):
        return TidySuggestion(
            field=field, now=None, value="v", reason="", sure=sure, fills=fills, changed=changed
        )

    view = TidyItem(
        id="i", item_id="x", name="n", url=None, revision=1, state="ready",
        suggestions=[
            s("name", fills=False), s("description"), s("notes", sure=False),
            s("manufacturer", changed=True),
        ],
        tags=[TagPick(id="t1", name="a", new=False, sure=True),
              TagPick(id=None, name="b", new=True, sure=True),
              TagPick(id="t2", name="c", new=False, sure=False)],
    )  # fmt: skip
    assert sure_ticks(view) == Ticked(("description",), ("t1",), False)


def test_tidy_changes_is_only_what_is_ticked():
    result = {"fields": {"name": NAME, "notes": DESC}, "place": {"id": "p"}}
    current = {"tags": [{"id": "a"}], "parent": {"id": "q"}}
    assert tidy_changes(current, Ticked(("name",)), result) == {"name": "Cordless drill"}
    assert tidy_changes(current, Ticked((), ("b", "a")), result) == {"tagIds": ["a", "b"]}
    assert tidy_changes(current, Ticked((), (), True), result) == {"parentId": "p"}
    assert tidy_changes({**current, "locationId": "q"}, Ticked((), (), True), result) == {
        "parentId": "p", "locationId": "p"
    }  # fmt: skip


async def saved_one(hb, **item_kw):
    item = put(hb, "IMG_1", description="", **item_kw)
    tid, iid = await make(hb, item, fields={"name": NAME, "description": DESC})
    assert (await approve(hb, tid, iid, fields=["name", "description"])).status_code == 200
    return item, tid, iid


async def undo(hb, tid, iid, rev=None, **kw):
    rev = rev or await revision(hb, iid)
    return await hb.client.post(item_url(tid, iid, "/undo"), json={"revision": rev, **kw})


async def test_undo_restores_tidy_fields_only(hb):
    item, tid, iid = await saved_one(hb)
    r = await undo(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "undone"
    assert stored(hb, item)["name"] == "IMG_1" and stored(hb, item)["description"] == ""
    assert hb.fake.puts[-1]["name"] == "IMG_1"


async def test_undo_refuses_when_changed(hb):
    item, tid, iid = await saved_one(hb)
    stored(hb, item)["quantity"] = 7  # something tidy did not touch
    r = await undo(hb, tid, iid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "item_changed"
    assert stored(hb, item)["name"] == "Cordless drill" and (await row(hb, iid))["state"] == "saved"
    r = await undo(hb, tid, iid, anyway=True)
    assert r.status_code == 200
    assert stored(hb, item)["name"] == "IMG_1" and stored(hb, item)["quantity"] == 7


async def test_undo_keeps_created_tags(hb):
    item = put(hb, "Drill")
    tags = [{"id": None, "name": "Fresh", "new": True, "sure": True}]
    tid, iid = await make(hb, item, tags=tags)
    assert (await approve(hb, tid, iid, tags=["Fresh"])).status_code == 200
    assert (await undo(hb, tid, iid)).status_code == 200
    assert stored(hb, item)["tags"] == []  # taken off the item
    assert [t["name"] for t in hb.fake.tags[hb.collection]] == ["Fresh"]  # but still in Homebox
    assert not [c for c in hb.fake.calls if c[0] == "DELETE"]


async def test_undo_puts_the_place_back(hb):
    shed, bench = hb.fake.place("Shed"), hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [shed, bench]
    item = put(hb, "Drill", parent={"id": shed["id"]})
    tid, iid = await make(hb, item, place={"id": bench["id"], "reason": ""})
    assert (await approve(hb, tid, iid, place=True)).status_code == 200
    assert stored(hb, item)["parent"]["id"] == bench["id"]
    assert (await undo(hb, tid, iid)).status_code == 200
    assert stored(hb, item)["parent"]["id"] == shed["id"]


async def test_undo_needs_saved_and_the_right_revision(hb):
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, fields={"name": NAME})
    assert (await undo(hb, tid, iid, 1)).status_code == 409  # nothing saved yet
    _, tid, iid = await saved_one(hb)
    assert (await undo(hb, tid, iid, 99)).json()["error"]["code"] == "stale"


async def test_undo_of_a_deleted_item(hb):
    item, tid, iid = await saved_one(hb)
    del hb.fake.items[hb.collection][item]
    r = await undo(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "gone"


def _calls(file: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    tree = ast.parse(file.read_text())
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in {"update_item", "create_tag", "delete_item"}:
                        found.setdefault(fn.name, set()).add(node.func.attr)
    return found


def test_only_tidy_save_writes():
    """Only `approve` (through `_write`) and `undo` write, nothing deletes, and no other tidy
    module writes at all."""
    assert _calls(SRC / "tidy" / "save.py") == {
        "_write": {"update_item"},
        "_tag_ids_for": {"create_tag"},
        "undo": {"update_item"},
    }
    callers = {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(ast.parse((SRC / "tidy" / "save.py").read_text()))
        if isinstance(n, ast.Call)
    }
    assert {"_write", "_resolve_tags", "_tag_ids_for"} <= callers
    for file in (SRC / "tidy").glob("*.py"):
        if file.name != "save.py":
            assert not _calls(file), file.name
    # approve is the only caller of _write, and _write the only caller of _resolve_tags
    for name, only in (
        ("_write", "approve"),
        ("_resolve_tags", "_write"),
        ("_tag_ids_for", "_resolve_tags"),
    ):
        users = {
            fn.name
            for fn in ast.walk(ast.parse((SRC / "tidy" / "save.py").read_text()))
            if isinstance(fn, ast.AsyncFunctionDef)
            for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
        }
        assert users == {only}, (name, users)


async def test_nothing_written_without_approve(hb):
    """Looking, listing, asking again, dismissing and the AI finishing never write."""
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    for method, url, b in (
        ("GET", "/api/v1/tidies/" + tid, None),
        ("GET", item_url(tid, iid), None),
        ("POST", item_url(tid, iid, "/dismiss"), {"revision": 1}),
        ("POST", item_url(tid, iid, "/again"), {"revision": 2}),
    ):
        await hb.client.request(method, url, **({"json": b} if b else {}))
    assert all(c[0] == "GET" for c in hb.fake.calls)
    assert hb.fake.puts == [] and hb.fake.tag_posts == [] and hb.fake.posts == []


async def test_start_up_fails_what_was_saving(hb):
    """A crash mid-save leaves `saving`; at start-up it becomes failed, which a person can leave."""
    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    await hb.app.state.db.execute("UPDATE tidy_items SET state = 'saving' WHERE id = ?", (iid,))
    await hb.app.state.tidier.start()
    await hb.app.state.tidier.stop()
    got = await row(hb, iid)
    assert got["state"] == "failed" and got["problem"] == "May have been saved. Check Homebox."
    r = await hb.client.post(item_url(tid, iid, "/dismiss"), json={"revision": got["revision"]})
    assert r.status_code == 200 and r.json()["state"] == "dismissed"
    # and a failed one can be asked again
    await hb.app.state.db.execute("UPDATE tidy_items SET state = 'saving' WHERE id = ?", (iid,))
    await hb.app.state.tidier.start()
    await hb.app.state.tidier.stop()
    got = await row(hb, iid)
    r = await hb.client.post(item_url(tid, iid, "/again"), json={"revision": got["revision"]})
    assert r.status_code == 200 and r.json()["state"] == "queued"


async def test_two_approves_make_a_new_tag_once(hb):
    tags = [{"id": None, "name": "Power tools", "new": True, "sure": True}]
    one, two = put(hb, "Drill"), put(hb, "Saw")
    t1, i1 = await make(hb, one, tags=tags)
    t2, i2 = await make(hb, two, tags=tags)
    answers = await asyncio.gather(
        approve(hb, t1, i1, tags=["Power tools"]), approve(hb, t2, i2, tags=["Power tools"])
    )
    assert [a.status_code for a in answers] == [200, 200]
    assert hb.fake.tag_posts == [{"name": "Power tools"}]
    made = hb.fake.tags[hb.collection][0]["id"]
    assert [t["id"] for t in stored(hb, one)["tags"]] == [made]
    assert [t["id"] for t in stored(hb, two)["tags"]] == [made]


async def test_a_new_tag_clears_the_saved_tag_list(hb):
    await hb.app.state.db.execute(
        "INSERT INTO collection_tags (collection_id, tags, fetched_at) VALUES (?, '[]', ?)",
        (hb.collection, "2999-01-01T00:00:00+00:00"),
    )
    item = put(hb, "Drill")
    tags = [{"id": None, "name": "Fresh", "new": True, "sure": True}]
    tid, iid = await make(hb, item, tags=tags)
    assert (await approve(hb, tid, iid, tags=["Fresh"])).status_code == 200
    assert await hb.app.state.db.fetchone("SELECT 1 FROM collection_tags") is None


async def test_double_undo_writes_once(hb):
    item, tid, iid = await saved_one(hb)
    rev = await revision(hb, iid)
    puts = len(hb.fake.puts)
    answers = await asyncio.gather(undo(hb, tid, iid, rev), undo(hb, tid, iid, rev))
    assert sorted(a.status_code for a in answers) == [200, 409]
    assert len(hb.fake.puts) == puts + 1
    late = await undo(hb, tid, iid, rev)
    assert late.status_code == 409 and len(hb.fake.puts) == puts + 1


async def test_undo_of_a_move_from_no_place_puts_back_the_rest(hb):
    bench = hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [bench]
    item = put(hb, "Drill")  # no place yet
    tid, iid = await make(hb, item, fields={"name": NAME}, place={"id": bench["id"], "reason": ""})
    assert (await approve(hb, tid, iid, fields=["name"], place=True)).status_code == 200
    r = await undo(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "undone"
    assert r.json()["problem"] == "Everything else is back. Move it back in Homebox."
    assert stored(hb, item)["name"] == "Drill"
    assert stored(hb, item)["parent"]["id"] == bench["id"]  # the place is left alone
    assert "parentId" not in hb.fake.puts[-1] or hb.fake.puts[-1]["parentId"] == bench["id"]
    assert (await row(hb, iid))["problem"] == r.json()["problem"]


async def test_undo_changed_then_anyway_with_the_same_revision(hb):
    item, tid, iid = await saved_one(hb)
    stored(hb, item)["quantity"] = 7
    rev = await revision(hb, iid)
    puts = len(hb.fake.puts)
    r = await undo(hb, tid, iid, rev)
    assert r.status_code == 409 and r.json()["error"]["code"] == "item_changed"
    assert await revision(hb, iid) == rev and len(hb.fake.puts) == puts  # nothing used up
    r = await undo(hb, tid, iid, rev, anyway=True)
    assert r.status_code == 200 and r.json()["state"] == "undone"
    assert stored(hb, item)["name"] == "IMG_1" and stored(hb, item)["quantity"] == 7


# -- a save whose reply was lost: read back, never write again ----------------------------------


async def lost_reply(hb, monkeypatch, *, read_fails=False, more=None):
    """Approve a name change whose answer is lost. With `read_fails` the read-back fails too."""
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME, **(more or {})})
    broken = {"on": False}

    async def after():
        broken["on"] = read_fails

    real = HomeboxClient.item

    async def item_read(self, item_id):
        if broken["on"]:
            raise HomeboxUnavailable("down")
        return await real(self, item_id)

    monkeypatch.setattr(HomeboxClient, "item", item_read)
    hb.fake.after_write, hb.fake.lose_answer = after, True
    r = await approve(hb, tid, iid, fields=["name"])
    hb.fake.after_write, hb.fake.lose_answer = None, False
    broken["on"] = False
    return item, tid, iid, r


async def test_timed_out_save_confirmed_by_read_back_is_undoable(hb, monkeypatch):
    item, tid, iid, r = await lost_reply(hb, monkeypatch)
    assert r.status_code == 200 and r.json()["state"] == "saved" and r.json()["recovered"]
    assert len(hb.fake.puts) == 1 and stored(hb, item)["name"] == "Cordless drill"
    u = await undo(hb, tid, iid)
    assert u.status_code == 200 and u.json()["state"] == "undone"
    assert stored(hb, item)["name"] == "IMG_1"


async def test_timed_out_save_not_in_homebox_is_released(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    tries = []

    async def never_left(self, item_id, current, changes):
        tries.append(item_id)
        raise HomeboxUnavailable("timeout", maybe_done=True)

    monkeypatch.setattr(HomeboxClient, "update_item", never_left)
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 503 and len(tries) == 1 and not hb.fake.puts
    assert (await row(hb, iid))["state"] == "ready"
    shown = (await hb.client.get(item_url(tid, iid))).json()
    assert shown["state"] == "ready" and not shown["reached"]


async def test_read_back_failure_releases_then_view_shows_reached(hb, monkeypatch):
    item, tid, iid, r = await lost_reply(hb, monkeypatch, read_fails=True)
    assert r.status_code == 503 and len(hb.fake.puts) == 1
    assert (await row(hb, iid))["state"] == "ready"
    shown = (await hb.client.get(item_url(tid, iid))).json()
    assert shown["state"] == "ready" and shown["reached"]
    assert not any(s["changed"] for s in shown["suggestions"])


async def confirm(hb, tid, iid, rev=None):
    rev = rev or await revision(hb, iid)
    return await hb.client.post(item_url(tid, iid, "/confirm"), json={"revision": rev})


async def test_confirm_never_writes(hb, monkeypatch):
    item, tid, iid, _ = await lost_reply(hb, monkeypatch, read_fails=True)
    puts = len(hb.fake.puts)
    r = await confirm(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "saved" and not r.json()["reached"]
    assert len(hb.fake.puts) == puts and r.json()["applied"] == ["name"]
    u = await undo(hb, tid, iid)
    assert u.status_code == 200 and stored(hb, item)["name"] == "IMG_1"
    assert len(hb.fake.puts) == puts + 1  # only undo wrote


async def test_confirm_refuses_when_homebox_differs(hb, monkeypatch):
    item, tid, iid, _ = await lost_reply(hb, monkeypatch, read_fails=True)
    stored(hb, item)["name"] = "Somebody else's"
    rev, puts = await revision(hb, iid), len(hb.fake.puts)
    r = await confirm(hb, tid, iid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "item_changed"
    assert r.json()["error"]["changes"] == ["name"]
    assert (await row(hb, iid))["state"] == "ready" and await revision(hb, iid) == rev
    assert len(hb.fake.puts) == puts


async def test_confirm_stale_revision_refused(hb, monkeypatch):
    item, tid, iid, _ = await lost_reply(hb, monkeypatch, read_fails=True)
    r = await confirm(hb, tid, iid, rev=(await revision(hb, iid)) - 1)
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale"
    assert (await row(hb, iid))["state"] == "ready"


async def test_undo_of_place_only_move_from_no_place_sends_no_put(hb):
    bench = hb.fake.place("Bench")
    hb.fake.trees[hb.collection] = [bench]
    item = put(hb, "Drill")
    tid, iid = await make(hb, item, place={"id": bench["id"], "reason": ""})
    assert (await approve(hb, tid, iid, place=True)).status_code == 200
    puts = len(hb.fake.puts)
    r = await undo(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "undone"
    assert len(hb.fake.puts) == puts


# -- a row that may already be in Homebox is never sent again -----------------------------------


async def reached_row(hb, monkeypatch):
    """A lost tag-and-name save whose read-back failed: the row is ready and `reached`."""
    item, tid, iid, _ = await lost_reply(
        hb, monkeypatch, read_fails=True, more={"description": DESC}
    )
    return item, tid, iid


async def test_approve_refuses_a_reached_row(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    before, puts, rev = (await row(hb, iid))["before"], len(hb.fake.puts), await revision(hb, iid)
    r = await approve(hb, tid, iid, rev=rev, rid="r2", fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "reached"
    assert "may already be in Homebox" in r.json()["error"]["message"]
    assert len(hb.fake.puts) == puts and (await row(hb, iid))["before"] == before
    assert (await row(hb, iid))["state"] == "ready"


async def test_approve_sure_skips_a_reached_row(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    puts, before = len(hb.fake.puts), (await row(hb, iid))["before"]
    r = await hb.client.post(f"/api/v1/tidies/{tid}/approve-sure")
    assert r.status_code == 200 and r.json() == {"approved": 0, "left": 1}
    assert len(hb.fake.puts) == puts and (await row(hb, iid))["before"] == before


async def test_chat_proposal_cannot_resend_a_reached_row(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    await hb.app.state.db.execute("UPDATE tidies SET origin = 'chat' WHERE id = ?", (tid,))
    puts, before = len(hb.fake.puts), (await row(hb, iid))["before"]
    r = await approve(hb, tid, iid, rev=await revision(hb, iid), rid="r3", fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "reached"
    assert len(hb.fake.puts) == puts and (await row(hb, iid))["before"] == before


async def test_approve_on_a_reached_row_of_a_deleted_chat_keeps_it_ready(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    await hb.app.state.db.execute(
        "UPDATE tidies SET origin = 'chat', chat_id = NULL WHERE id = ?", (tid,)
    )
    r = await approve(hb, tid, iid, rev=await revision(hb, iid), rid="r3", fields=["name"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "reached"
    assert (await row(hb, iid))["state"] == "ready"
    c = await confirm(hb, tid, iid)
    assert c.status_code == 200 and c.json()["state"] == "saved"


async def test_a_failed_save_never_marks_the_shared_error(hb, monkeypatch):
    from whatsit import memberships
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})

    async def down(self, item_id, current, changes):
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "update_item", down)
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 503
    assert not hasattr(memberships._UNAVAILABLE, "maybe_done")  # one request leaves no mark


async def test_again_refuses_a_reached_row(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    before = (await row(hb, iid))["before"]
    a = await hb.client.post(
        item_url(tid, iid, "/again"), json={"revision": await revision(hb, iid)}
    )
    assert a.status_code == 409 and a.json()["error"]["code"] == "reached"
    got = await row(hb, iid)
    assert got["before"] == before and got["state"] == "ready"


async def test_dismissing_or_asking_again_keeps_a_reached_rows_record(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    before = (await row(hb, iid))["before"]
    rev = await revision(hb, iid)
    d = await hb.client.post(item_url(tid, iid, "/dismiss"), json={"revision": rev})
    assert d.status_code == 409 and d.json()["error"]["code"] == "reached"
    # a row set aside before the rule, with its record: again refuses, and it shows as reached
    await hb.app.state.db.execute("UPDATE tidy_items SET state = 'dismissed' WHERE id = ?", (iid,))
    rev = await revision(hb, iid)
    a = await hb.client.post(item_url(tid, iid, "/again"), json={"revision": rev})
    assert a.status_code == 409 and a.json()["error"]["code"] == "reached"
    assert (await row(hb, iid))["before"] == before
    shown = (await hb.client.get(item_url(tid, iid))).json()
    assert shown["state"] == "dismissed" and shown["reached"]
    c = await confirm(hb, tid, iid)  # a way out of the dead end
    assert c.status_code == 200 and c.json()["state"] == "saved"


async def test_failed_after_restart_row_keeps_its_record(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    before = (await row(hb, iid))["before"]
    await hb.app.state.db.execute(  # what a restart mid-save does
        "UPDATE tidy_items SET state = 'failed', problem = 'x', revision = revision + 1 "
        "WHERE id = ?", (iid,),
    )  # fmt: skip
    for tail in ("/again", "/dismiss"):
        r = await hb.client.post(
            item_url(tid, iid, tail), json={"revision": await revision(hb, iid)}
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "reached", tail
    assert (await row(hb, iid))["before"] == before and (await row(hb, iid))["state"] == "failed"
    assert (await hb.client.get(item_url(tid, iid))).json()["reached"]
    c = await confirm(hb, tid, iid)
    assert c.status_code == 200 and c.json()["state"] == "saved"
    stored(hb, item)["quantity"] = 7  # changed since: undo goes through the same check
    u = await undo(hb, tid, iid)
    assert u.status_code == 409 and u.json()["error"]["code"] == "item_changed"
    assert (await row(hb, iid))["state"] == "saved"
    u = await undo(hb, tid, iid, anyway=True)
    assert u.status_code == 200 and stored(hb, item)["name"] == "IMG_1"


async def test_a_saving_row_is_not_reached(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    assert (await hb.client.get(item_url(tid, iid))).json()["reached"]
    await hb.app.state.db.execute("UPDATE tidy_items SET state = 'saving' WHERE id = ?", (iid,))
    shown = (await hb.client.get(item_url(tid, iid))).json()
    assert shown["state"] == "saving" and not shown["reached"]


async def newer_save(hb, iid):
    """Another tidy saved the same item after this row was set aside."""
    db = hb.app.state.db
    old = await row(hb, iid)
    await db.execute("UPDATE tidy_items SET state = 'dismissed' WHERE id = ?", (iid,))
    await db.execute(
        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, position, "
        "state, saved_at) VALUES (?, ?, ?, ?, ?, ?, 9, 'saved', '2999-01-01T00:00:00Z')",
        (new_id(), old["tidy_id"], old["user_id"], old["collection_id"], old["item_id"], "n"),
    )


async def test_confirm_refuses_when_a_newer_save_exists(hb, monkeypatch):
    for state in ("dismissed", "failed"):
        item, tid, iid = await reached_row(hb, monkeypatch)
        await newer_save(hb, iid)
        await hb.app.state.db.execute("UPDATE tidy_items SET state = ? WHERE id = ?", (state, iid))
        r = await confirm(hb, tid, iid)
        assert r.status_code == 409 and r.json()["error"]["code"] == "newer_save", state
        assert "saved again" in r.json()["error"]["message"]
        assert (await row(hb, iid))["state"] == state
        shown = (await hb.client.get(item_url(tid, iid))).json()
        assert shown["superseded"] and not shown["reached"], state
        await hb.app.state.db.execute("DELETE FROM tidy_items")


async def test_newer_save_by_another_member_also_blocks(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    await newer_save(hb, iid)
    await hb.app.state.db.execute(
        "UPDATE tidy_items SET user_id = user_id + 100 WHERE state = 'saved'"
    )
    await hb.app.state.db.execute("UPDATE tidy_items SET state = 'dismissed' WHERE id = ?", (iid,))
    r = await confirm(hb, tid, iid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "newer_save"


async def test_older_set_aside_record_yields_to_a_newer_one(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    db = hb.app.state.db
    await db.execute("UPDATE tidy_items SET state = 'dismissed' WHERE id = ?", (iid,))
    old = await row(hb, iid)
    await db.execute(
        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, position, "
        "state, before) VALUES (?, ?, ?, ?, ?, 'n', 9, 'dismissed', ?)",
        (new_id(), tid, old["user_id"], old["collection_id"], old["item_id"], old["before"]),
    )
    r = await confirm(hb, tid, iid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "newer_save"


async def test_the_newest_set_aside_row_is_still_confirmable(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    db = hb.app.state.db
    await db.execute("UPDATE tidy_items SET state = 'dismissed' WHERE id = ?", (iid,))
    old = await row(hb, iid)
    await db.execute(  # an older save of the same item: rowid below this row's
        "INSERT INTO tidy_items (rowid, id, tidy_id, user_id, collection_id, item_id, name, "
        "position, state, saved_at) VALUES (-1, ?, ?, ?, ?, ?, 'n', 9, 'saved', '2000-01-01')",
        (new_id(), tid, old["user_id"], old["collection_id"], old["item_id"]),
    )
    r = await confirm(hb, tid, iid)
    assert r.status_code == 200 and r.json()["state"] == "saved"


async def test_dismiss_without_a_record_needs_no_homebox(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    reads = []

    async def down(self, *args):
        reads.append(args)
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "item", down)
    monkeypatch.setattr(HomeboxClient, "places", down)
    d = await hb.client.post(
        item_url(tid, iid, "/dismiss"), json={"revision": await revision(hb, iid)}
    )
    assert d.status_code == 200 and d.json()["state"] == "dismissed" and reads == []


async def test_dismiss_with_a_record_and_homebox_down_is_refused(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item, tid, iid = await reached_row(hb, monkeypatch)

    async def down(self, *args):
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "item", down)
    d = await hb.client.post(
        item_url(tid, iid, "/dismiss"), json={"revision": await revision(hb, iid)}
    )
    assert d.status_code == 503 and (await row(hb, iid))["state"] == "ready"


async def test_again_after_a_failed_save_that_never_landed_still_works(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})

    async def down(self, item_id, current, changes):
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "update_item", down)
    assert (await approve(hb, tid, iid, fields=["name"])).status_code == 503
    assert (await row(hb, iid))["before"] and "intended" in (await row(hb, iid))["before"]
    d = await hb.client.post(
        item_url(tid, iid, "/dismiss"), json={"revision": await revision(hb, iid)}
    )
    assert d.status_code == 200
    a = await hb.client.post(
        item_url(tid, iid, "/again"), json={"revision": await revision(hb, iid)}
    )
    assert a.status_code == 200 and (await row(hb, iid))["before"] is None


async def test_save_failing_after_chat_deleted_dismisses(hb, monkeypatch):
    from whatsit.chat.store import new_chat
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    db = hb.app.state.db
    chat = await new_chat(db, hb.user, hb.collection)
    await db.execute("UPDATE tidies SET origin = 'chat', chat_id = ? WHERE id = ?", (chat, tid))

    async def deleted_midway(self, item_id, current, changes):
        r = await hb.client.delete(f"/api/v1/chats/{chat}")  # while the save is under way
        assert r.status_code == 204
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "update_item", deleted_midway)
    r = await approve(hb, tid, iid, fields=["name"])
    assert r.status_code == 503
    got = await row(hb, iid)
    assert got["state"] == "dismissed" and not hb.fake.puts
    assert (await db.fetchone("SELECT chat_id FROM tidies WHERE id = ?", (tid,)))["chat_id"] is None


async def _chat_tidy(hb, tid):
    from whatsit.chat.store import new_chat

    chat = await new_chat(hb.app.state.db, hb.user, hb.collection)
    await hb.app.state.db.execute(
        "UPDATE tidies SET origin = 'chat', chat_id = ? WHERE id = ?", (chat, tid)
    )
    return chat


async def test_lost_reply_after_chat_deleted_stays_ready(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    chat = await _chat_tidy(hb, tid)
    broken = {"on": False}

    async def after():  # the write landed; the chat is deleted; the read-back then fails
        assert (await hb.client.delete(f"/api/v1/chats/{chat}")).status_code == 204
        broken["on"] = True

    real = HomeboxClient.item

    async def item_read(self, item_id):
        if broken["on"]:
            raise HomeboxUnavailable("down")
        return await real(self, item_id)

    monkeypatch.setattr(HomeboxClient, "item", item_read)
    hb.fake.after_write, hb.fake.lose_answer = after, True
    r = await approve(hb, tid, iid, fields=["name"])
    hb.fake.after_write, hb.fake.lose_answer, broken["on"] = None, False, False
    assert r.status_code == 503 and len(hb.fake.puts) == 1
    assert (await row(hb, iid))["state"] == "ready"
    shown = (await hb.client.get(item_url(tid, iid))).json()
    assert shown["reached"]
    c = await confirm(hb, tid, iid)
    assert c.status_code == 200 and c.json()["state"] == "saved"


async def test_cancelled_save_after_chat_deleted_stays_ready(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxClient
    from whatsit.schemas import ApproveIn

    item = put(hb, "IMG_1")
    tid, iid = await make(hb, item, fields={"name": NAME})
    chat = await _chat_tidy(hb, tid)

    async def cancelled(self, item_id, current, changes):
        assert (await hb.client.delete(f"/api/v1/chats/{chat}")).status_code == 204
        raise asyncio.CancelledError

    monkeypatch.setattr(HomeboxClient, "update_item", cancelled)
    from whatsit.tidy.save import approve as approve_direct

    with pytest.raises(asyncio.CancelledError):
        await approve_direct(
            hb.app.state, hb.user, tid, iid,
            ApproveIn(revision=1, request_id="r1", fields=["name"]),
        )  # fmt: skip
    assert (await row(hb, iid))["state"] == "ready"


async def test_chat_delete_leaves_a_reached_row_ready(hb, monkeypatch):
    item, tid, iid = await reached_row(hb, monkeypatch)
    chat = await _chat_tidy(hb, tid)
    assert (await hb.client.delete(f"/api/v1/chats/{chat}")).status_code == 204
    assert (await row(hb, iid))["state"] == "ready"
    assert (await hb.client.get(item_url(tid, iid))).json()["reached"]
    listed = (await hb.client.get(f"/api/v1/collections/{hb.collection}/tidies")).json()
    assert tid in [x["id"] for x in listed]  # still findable in Tidy
    c = await confirm(hb, tid, iid)
    assert c.status_code == 200 and c.json()["state"] == "saved"
