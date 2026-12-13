"""Undo: a saved item that whatsit made is deleted from Homebox only when nobody changed it."""

import ast
import json
from pathlib import Path

import pytest
import respx
from save_kit import KEYS, SESSION, open_world

import whatsit
from whatsit.autosave import consider
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient
from whatsit.schemas import User
from whatsit.sessions import find_draft
from whatsit.undo import changes, undo

SRC = Path(whatsit.__file__).parent


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        w.state.saver = w.saver()
        yield w
        await w.close()


def who(w, name="Alex"):
    return User(id=w.people[name], name=name, email=None, is_admin=False)


async def saved(w, **value):
    (did,) = await w.seed(**value)
    await w.state.saver.save_session(SESSION)
    await w.state.saver.drain()
    assert (await w.draft(did))["state"] == "saved"
    return did


async def run(w, did, *, revision=None, anyway=False, by="Alex"):
    row = await find_draft(w.db, did)
    return await undo(
        w.db, w.state.memberships, row, row.revision if revision is None else revision, anyway,
        who(w, by),
    )  # fmt: skip


def deletes(w):
    return [c for c in w.fake.calls if c[0] == "DELETE"]


async def test_undo_deletes_unchanged_item(world):
    w = world
    did = await saved(w)
    before = await w.draft(did)
    assert json.loads(before["saved_item"])["name"] == "Hammer"
    out = await run(w, did, by="Bea")
    assert w.items() == [] and len(deletes(w)) == 1
    assert deletes(w)[0][2] == KEYS["Bea"]  # the undoer's key
    row = await w.draft(did)
    assert out.state == "ready" and row["state"] == "ready"
    assert row["touched_at"] is not None and row["undone_at"] is not None
    assert row["homebox_id"] is None and row["saved_item"] is None
    assert (row["approved_by"], row["approved_at"], row["approved_how"]) == (None, None, None)
    assert await w.steps(did) == {}
    assert row["revision"] == before["revision"] + 1


async def test_undo_deletes_the_label_row(world):
    w = world
    did = await saved(w)
    await w.db.execute(
        "INSERT INTO labels (id, draft_id, session_id, state, created_at) "
        "VALUES ('l1', ?, ?, 'ready', 'now')",
        (did, SESSION),
    )
    group = (await w.draft(did))["group_id"]
    await w.db.execute(
        "INSERT INTO jobs (id, kind, group_id, version, state, asked, photo_ids, created_at, "
        "draft_id, draft_rev) VALUES ('j1', 'label', ?, 0, 'queued', 1, '[]', 'now', ?, 2)",
        (group, did),
    )
    await run(w, did)
    assert await w.db.fetchone("SELECT 1 FROM labels") is None
    job = await w.db.fetchone("SELECT state FROM jobs WHERE id = 'j1'")
    assert job["state"] == "superseded"


async def test_undo_after_change_lists_changes(world):
    w = world
    did = await saved(w)
    item = w.items()[0]
    item["name"] = "Mallet"
    item["attachments"].append({"id": "new-photo", "title": "x", "primary": False})
    with pytest.raises(ApiError) as e:
        await run(w, did)
    assert (e.value.status, e.value.code) == (409, "item_changed")
    listed = {c["field"] for c in e.value.extra["changes"]}
    assert listed == {"name", "photos"}
    name = next(c for c in e.value.extra["changes"] if c["field"] == "name")
    assert (name["saved"], name["now"]) == ("Hammer", "Mallet")
    assert deletes(w) == [] and len(w.items()) == 1
    assert (await w.draft(did))["state"] == "saved"


async def test_undo_anyway_deletes(world):
    w = world
    did = await saved(w)
    w.items()[0]["name"] = "Mallet"
    await run(w, did, anyway=True)
    assert w.items() == [] and len(deletes(w)) == 1
    assert (await w.draft(did))["state"] == "ready"


async def test_undo_of_missing_item_is_done(world):
    w = world
    did = await saved(w)
    w.fake.items[w.cid].clear()
    out = await run(w, did)
    assert out.state == "ready" and deletes(w) == []
    assert (await w.draft(did))["undone_at"] is not None


async def test_undo_never_for_target(world):
    w = world
    did = await saved(w)
    await w.db.execute("UPDATE drafts SET target_id = ? WHERE id = ?", (w.items()[0]["id"], did))
    with pytest.raises(ApiError) as e:
        await run(w, did)
    assert (e.value.status, e.value.code) == (422, "cannot_undo")
    # no create step either: not made by whatsit
    did2 = await saved(w, name="Saw")
    await w.db.execute("DELETE FROM save_steps WHERE draft_id = ? AND step = 'create'", (did2,))
    with pytest.raises(ApiError) as e:
        await run(w, did2)
    assert e.value.code == "cannot_undo" and deletes(w) == []


async def test_undo_refused_once_photos_are_purged(world):
    w = world
    did = await saved(w)
    await w.db.execute("UPDATE photos SET purged_at = '2026-12-12T10:00:00Z'")
    with pytest.raises(ApiError) as e:
        await run(w, did)
    assert (e.value.status, e.value.code) == (422, "cannot_undo")
    assert "only in Homebox" in e.value.message and deletes(w) == []


async def test_undone_draft_not_auto_saved_again(world):
    w = world
    did = await saved(w)
    await w.db.execute(
        "UPDATE sessions SET auto_save_by = ?, auto_save_at = '2026-12-12T00:00:00.000000Z' "
        "WHERE id = ?",
        (w.people["Alex"], SESSION),
    )
    await w.db.execute("UPDATE drafts SET checked_rev = revision WHERE id = ?", (did,))
    await run(w, did)
    assert await consider(w.state, did) is False
    await w.state.saver.drain()
    assert (await w.draft(did))["state"] == "ready" and w.items() == []


async def test_saved_again_after_undo_can_be_undone_again(world):
    w = world
    did = await saved(w)
    await run(w, did)
    await w.db.execute(
        "UPDATE drafts SET state = 'approved', approved_by = ?, approved_at = ?, "
        "approved_how = 'one' WHERE id = ?",
        (w.people["Alex"], "2026-12-12T10:00:00.000000Z", did),
    )
    await w.state.saver.save_session(SESSION)
    await w.state.saver.drain()
    assert (await w.draft(did))["state"] == "saved" and len(w.items()) == 1
    out = await run(w, did)
    assert out.state == "ready" and w.items() == []


async def test_undo_stale_revision_is_refused(world):
    w = world
    did = await saved(w)
    row = await find_draft(w.db, did)
    with pytest.raises(ApiError) as e:
        await run(w, did, revision=row.revision + 1)
    assert (e.value.status, e.value.code) == (409, "draft_changed")
    assert deletes(w) == [] and len(w.items()) == 1


def test_changes_uses_plain_words():
    a = {"name": "A", "modelNumber": "1", "tags": ["t1"]}
    b = {"name": "A", "modelNumber": "2", "tags": ["t1", "t2"]}
    assert changes(a, b) == [
        {"field": "model", "saved": "1", "now": "2"},
        {"field": "tags", "saved": ["t1"], "now": ["t1", "t2"]},
    ]


def test_only_undo_deletes_in_homebox():
    called = {}
    for file in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "delete_item"
            ):
                called.setdefault(file.name, 0)
                called[file.name] += 1
    assert set(called) == {"undo.py"}
    assert HomeboxClient.delete_item  # defined, and only undo.py calls it
