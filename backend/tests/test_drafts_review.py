"""Editing, approving and skipping drafts: one change at a time, never over someone else's."""

import asyncio
import json
import types
from datetime import UTC, datetime

import pytest
from jobs_kit import Fake, World, found
from pictures import jpeg
from shoot import add_draft, new_id, pictures_done, shoot_one

from whatsit.crops import PAD, crop_of
from whatsit.recognise.sizes import is_fastener


async def seed(hb, *, place=True, **kw):
    """A shot group with a draft in it: (session, group, photo, draft)."""
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    if place:
        r = await hb.client.patch(
            f"/api/v1/sessions/{sid}/groups/{gid}",
            json={"place_id": new_id(), "place_path": ["Shed"]},
        )
        assert r.status_code == 200
    did = await add_draft(hb.app.state.db, sid, gid, pid, **kw)
    return sid, gid, pid, did


async def patch(hb, did, revision=1, **body):
    return await hb.client.patch(f"/api/v1/drafts/{did}", json={"revision": revision, **body})


async def act(hb, did, what, revision=1):
    return await hb.client.post(f"/api/v1/drafts/{did}/{what}", json={"revision": revision})


async def draft_row(hb, did):
    return await hb.app.state.db.fetchone("SELECT * FROM drafts WHERE id = ?", (did,))


def code(r):
    return r.json()["error"]["code"]


# -- editing -------------------------------------------------------------------------------------


async def test_edit_keeps_ai_value(hb):
    _, _, _, did = await seed(hb)
    before = (await draft_row(hb, did))["ai_value"]
    r = await patch(hb, did, name="Claw hammer", quantity=3, notes="Loose")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["name"], body["quantity"], body["notes"]) == ("Claw hammer", 3, "Loose")
    assert body["revision"] == 2 and body["state"] == "ready"
    row = await draft_row(hb, did)
    assert row["ai_value"] == before and row["touched_at"] is not None


async def test_stale_revision_is_refused(hb):
    _, _, _, did = await seed(hb)
    assert (await patch(hb, did, name="First")).status_code == 200
    r = await patch(hb, did, name="Second")  # still says revision 1
    assert r.status_code == 409 and code(r) == "draft_changed"
    assert json.loads((await draft_row(hb, did))["value"])["name"] == "First"


async def test_parallel_approvals_one_wins(hb):
    _, _, _, did = await seed(hb)
    answers = await asyncio.gather(*(act(hb, did, "approve") for _ in range(20)))
    assert sorted(r.status_code for r in answers) == [200] + [409] * 19
    assert {code(r) for r in answers if r.status_code == 409} == {"draft_changed"}
    assert (await draft_row(hb, did))["revision"] == 2


async def test_typed_size_clears_size_checks(hb):
    _, _, _, did = await seed(hb, checks=["size_needed", "size_unconfirmed", "ai_unsure"])
    r = await patch(hb, did, size="M6 x 20 mm")
    assert r.json()["size"] == "M6 x 20 mm" and r.json()["checks"] == ["ai_unsure", "unchecked"]


async def test_no_size_button_clears_size_needed(hb):
    _, _, _, did = await seed(hb, checks=["size_needed"])
    r = await patch(hb, did, size_action="no_size")
    assert r.json()["checks"] == [] and r.json()["size"] == ""


async def test_confirm_size_clears_unconfirmed(hb):
    _, _, _, did = await seed(hb, size="20 mm", checks=["size_unconfirmed"])
    r = await patch(hb, did, size_action="confirm")
    assert r.json()["checks"] == [] and r.json()["size"] == "20 mm"


async def test_cleared_fastener_size_needs_size_again(hb):
    assert is_fastener("Hex bolt")
    _, _, _, did = await seed(hb, name="Hex bolt", size="M6 x 20 mm")
    r = await patch(hb, did, size="")
    assert r.json()["checks"] == ["size_needed", "unchecked"]
    _, _, _, other = await seed(hb, name="Mallet", size="1 kg")
    assert (await patch(hb, other, size="")).json()["checks"] == ["unchecked"]
    _, _, _, mixed = await seed(hb, name="Hex bolt", size="M6", checks=["assortment"])
    assert (await patch(hb, mixed, size="")).json()["checks"] == ["assortment", "unchecked"]


async def test_renaming_to_a_fastener_without_a_size_needs_a_size(hb):
    _, _, _, did = await seed(hb, name="Mallet", size="")
    r = await patch(hb, did, name="M4 screw")
    assert r.json()["checks"] == ["size_needed", "unchecked"]
    assert (await act(hb, did, "approve", 2)).status_code == 422


async def test_edit_returns_approved_to_ready(hb):
    _, _, _, did = await seed(hb)
    approved = await act(hb, did, "approve")
    assert approved.json()["state"] == "approved" and approved.json()["approved_by"]
    r = await patch(hb, did, 2, name="Other")
    assert r.status_code == 200
    assert r.json()["state"] == "ready" and r.json()["approved_by"] is None
    row = await draft_row(hb, did)
    assert row["approved_by"] is None and row["approved_at"] is None


async def test_edit_refused_once_partly_saved(hb):
    _, _, _, did = await seed(hb)
    await hb.app.state.db.execute(
        "INSERT INTO save_steps (draft_id, step, homebox_id, outcome) "
        "VALUES (?, 'create', 'x', 'done')",
        (did,),
    )
    r = await patch(hb, did, name="Late")
    assert r.status_code == 409 and code(r) == "draft_locked"
    assert "partly in Homebox" in r.json()["error"]["message"]
    assert json.loads((await draft_row(hb, did))["value"])["name"] == "Hammer"


async def test_edit_in_save_failed_returns_to_ready(hb):
    _, _, _, did = await seed(hb)
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = 'save_failed', problem = 'Nope', approved_by = 1 WHERE id = ?",
        (did,),
    )
    r = await patch(hb, did, name="Fixed")
    assert r.json()["state"] == "ready" and r.json()["problem"] is None


async def test_edit_refused_while_saving_or_saved(hb):
    for state in ("saving", "saved"):
        _, _, _, did = await seed(hb)
        await hb.app.state.db.execute("UPDATE drafts SET state = ? WHERE id = ?", (state, did))
        r = await patch(hb, did, name="Late")
        assert r.status_code == 409 and code(r) == "draft_locked"


async def test_photo_change_drops_the_old_crop(hb):
    sid, gid, pid, did = await seed(hb, box=[0.4, 0.4, 0.2, 0.2])
    from shoot import put_photo

    other = (await put_photo(hb.client, sid, gid, jpeg(), seq=2)).pid
    assert await pictures_done(hb.app, other) == "ready"
    first = await patch(hb, did, crop=[0.1, 0.1, 0.5, 0.5])
    assert first.json()["crop"] == [0.1, 0.1, 0.5, 0.5]
    r = await patch(hb, did, 2, photo_id=other)
    assert r.json()["photo_id"] == other and r.json()["box"] is None and r.json()["crop"] is None
    row = await draft_row(hb, did)
    assert row["crop"] is None and row["box"] is None
    foreign = (await seed(hb))[2]
    assert (await patch(hb, did, 3, photo_id=foreign)).status_code == 422


async def test_tags_must_belong_to_the_collection(hb):
    sid, _, _, did = await seed(hb, tags=[{"id": "old", "name": "Gone"}])
    tags = [{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}]
    await hb.app.state.db.execute(
        "INSERT INTO collection_tags (collection_id, tags, fetched_at) VALUES (?, ?, ?)",
        (hb.collection, json.dumps(tags), datetime.now(UTC).isoformat()),
    )
    await hb.app.state.settings.update({"ai_send_tags": False})  # the picker is not the AI
    listed = await hb.client.get(f"/api/v1/sessions/{sid}/tags")
    assert listed.status_code == 200 and listed.json() == tags
    bad = await patch(hb, did, tags=["a", "nope"])
    assert bad.status_code == 422
    assert json.loads((await draft_row(hb, did))["value"])["tags"] == [
        {"id": "old", "name": "Gone"}
    ]
    ok = await patch(hb, did, tags=["b", "old", "a", "a"])
    assert ok.status_code == 200
    assert [t["id"] for t in ok.json()["tags"]] == ["b", "old", "a"]
    assert ok.json()["tags"][0] == {"id": "b", "name": "Beta"}


# -- crops ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "crop",
    [
        [0.9, 0.9, 0.2, 0.2],  # runs outside the photo
        [-0.1, 0.1, 0.5, 0.5],
        [0.1, 0.1, 0.01, 0.5],  # under 2% wide
        [0.1, 0.1, 0.5, 0.019],
        [0.1, 0.1, 0.5],  # wrong length
        [0.1, 0.1, 0.5, 0.5, 0.1],
        [0.1, 0.1, 1.5, 0.5],
    ],
)
async def test_crop_is_validated(hb, crop):
    _, _, _, did = await seed(hb)
    r = await patch(hb, did, crop=crop)
    assert r.status_code == 422
    assert (await draft_row(hb, did))["crop"] is None


async def test_crop_can_be_set_and_cleared(hb):
    _, _, _, did = await seed(hb, box=[0.4, 0.4, 0.2, 0.2])
    r = await patch(hb, did, crop=[0.1, 0.2, 0.5, 0.6])
    assert r.json()["crop"] == [0.1, 0.2, 0.5, 0.6]
    r = await patch(hb, did, 2, crop=None)
    assert r.json()["crop"] == pytest.approx([0.384, 0.384, 0.232, 0.232])


def test_crop_pads_ai_box():
    assert PAD == 0.08
    assert crop_of((0.4, 0.4, 0.2, 0.2), None) == pytest.approx((0.384, 0.384, 0.232, 0.232))


def test_pad_is_clamped_to_the_photo():
    assert crop_of((0.0, 0.1, 0.5, 0.3), None) == pytest.approx((0.0, 0.076, 0.54, 0.348))
    assert crop_of((0.8, 0.8, 0.2, 0.2), None) == pytest.approx((0.784, 0.784, 0.216, 0.216))


def test_person_crop_not_padded():
    assert crop_of((0.4, 0.4, 0.2, 0.2), (0.1, 0.1, 0.3, 0.3)) == (0.1, 0.1, 0.3, 0.3)


def test_no_box_means_whole_photo():
    assert crop_of(None, None) is None


# -- approving -----------------------------------------------------------------------------------


async def test_approve_refused_while_size_needed(hb):
    _, _, _, did = await seed(hb, checks=["size_needed"])
    r = await act(hb, did, "approve")
    assert r.status_code == 422 and code(r) == "needs_size"
    assert r.json()["error"]["message"] == 'Choose a size, or tap "It has no size".'
    sid = (await draft_row(hb, did))["session_id"]
    await hb.app.state.db.execute(
        "UPDATE drafts SET checks = '[\"size_unconfirmed\"]' WHERE id = ?", (did,)
    )
    r = await act(hb, did, "approve")
    assert r.status_code == 422 and code(r) == "check_size"
    assert r.json()["error"]["message"] == "Confirm the size first."
    assert sid and (await draft_row(hb, did))["state"] == "ready"


async def test_approve_refused_without_place(hb):
    _, _, _, did = await seed(hb, place=False)
    r = await act(hb, did, "approve")
    assert r.status_code == 422 and code(r) == "needs_place"
    assert r.json()["error"]["message"] == "Choose a place for this item first."


async def test_approve_needs_homebox_key(hb):
    _, _, _, did = await seed(hb)
    await hb.app.state.db.execute("UPDATE users SET homebox_token = NULL")
    hb.fake.calls.clear()
    r = await act(hb, did, "approve")
    assert r.status_code == 409 and code(r) == "homebox_reconnect"
    assert (await draft_row(hb, did))["state"] == "ready" and hb.fake.calls == []


async def test_approve_sets_who_and_when(hb):
    _, _, _, did = await seed(hb)
    r = await act(hb, did, "approve")
    assert r.status_code == 200 and r.json()["approved_by"] == "test-user"
    row = await draft_row(hb, did)
    assert row["state"] == "approved" and row["approved_by"] == hb.user.id
    assert row["approved_at"] is not None and row["touched_at"] is not None


async def test_skip_and_reopen(hb):
    _, _, _, did = await seed(hb)
    skipped = await act(hb, did, "skip")
    assert skipped.json()["state"] == "skipped" and skipped.json()["revision"] == 2
    r = await patch(hb, did, 2, name="Nope")
    assert r.status_code == 409 and code(r) == "draft_locked"
    assert (await act(hb, did, "approve", 2)).status_code == 409
    back = await act(hb, did, "reopen", 2)
    assert back.json()["state"] == "ready" and back.json()["revision"] == 3
    approved = await act(hb, did, "approve", 3)
    assert approved.json()["state"] == "approved"
    reopened = await act(hb, did, "reopen", 4)
    assert reopened.json()["state"] == "ready" and reopened.json()["approved_by"] is None
    assert (await act(hb, did, "skip", 1)).status_code == 409  # stale


async def test_reopen_saving_only_while_waiting_for_a_key(hb):
    _, _, _, did = await seed(hb)
    db = hb.app.state.db
    await db.execute(
        "UPDATE drafts SET state = 'saving', approved_by = ? WHERE id = ?", (hb.user.id, did)
    )
    r = await act(hb, did, "reopen")
    assert r.status_code == 409 and code(r) == "draft_locked"  # the key is fine: it is being saved
    await db.execute("UPDATE users SET homebox_rejected_at = '2026-12-12T10:00:00Z'")
    r = await act(hb, did, "reopen")
    assert r.status_code == 200 and r.json()["state"] == "ready"


async def test_save_failed_reopen_and_keeps_steps(hb):
    _, _, _, did = await seed(hb)
    db = hb.app.state.db
    await db.execute("UPDATE drafts SET state = 'save_failed', problem = 'x' WHERE id = ?", (did,))
    await db.execute(
        "INSERT INTO save_steps (draft_id, step, outcome) VALUES (?, 'create', 'started')", (did,)
    )
    r = await act(hb, did, "reopen")
    assert r.json()["state"] == "ready" and r.json()["problem"] is None
    assert len(await db.fetchall("SELECT 1 FROM save_steps WHERE draft_id = ?", (did,))) == 1


async def test_moving_group_reopens_approved_drafts(hb):
    sid, gid, pid, did = await seed(hb)
    other = await add_draft(hb.app.state.db, sid, gid, pid, name="Saw")
    assert (await act(hb, did, "approve")).status_code == 200
    skipped = await add_draft(hb.app.state.db, sid, gid, pid, name="Pliers")
    assert (await act(hb, skipped, "skip")).status_code == 200
    r = await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": new_id(), "place_path": ["Box"]}
    )
    assert r.status_code == 200
    states = {
        d["id"]: d for d in (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"]
    }
    assert states[did]["state"] == "ready" and states[did]["approved_by"] is None
    assert states[did]["revision"] == 3
    assert states[other]["state"] == "ready" and states[other]["revision"] == 1
    assert states[skipped]["state"] == "skipped"


async def test_draft_of_deleted_photo_is_404(hb):
    sid, _, pid, did = await seed(hb)
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    for r in (
        await patch(hb, did),
        await act(hb, did, "approve"),
        await act(hb, did, "skip"),
        await act(hb, did, "reopen"),
    ):
        assert r.status_code == 404
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"]
    assert shown == []
    await hb.client.post(f"/api/v1/photos/{pid}/restore")
    assert (await patch(hb, did)).status_code == 200


async def test_drafts_view_carries_the_new_fields(hb):
    sid, _, _, did = await seed(hb, box=[0.4, 0.4, 0.2, 0.2])
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"][0]
    assert shown["state"] == "ready" and shown["revision"] == 1 and shown["problem"] is None
    assert shown["approved_by"] is None and shown["homebox_url"] is None
    assert shown["crop"] == pytest.approx([0.384, 0.384, 0.232, 0.232])
    await hb.app.state.db.execute("UPDATE drafts SET homebox_id = 'abc' WHERE id = ?", (did,))
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"][0]
    assert shown["homebox_url"] == "https://homebox.example.com/item/abc"


# -- what the reader may replace -----------------------------------------------------------------


async def test_reread_never_replaces_approved_or_edited(tmp_path):
    from whatsit.drafts import approve, edit
    from whatsit.schemas import DraftEdit
    from whatsit.sessions import find_draft

    w = await World.open(
        tmp_path / "w.db", Fake([found(name="A"), found(name="B"), found(name="C")])
    )
    try:
        gid = await w.shot()
        await w.db.execute("UPDATE photo_groups SET place_id = 'p1' WHERE id = ?", (gid,))
        w.clock.advance(7)
        await w.jobs.drain()
        rows = await w.db.fetchall(
            "SELECT id, value FROM drafts WHERE group_id = ? ORDER BY position", (gid,)
        )
        assert len(rows) == 3
        first, second, third = (r["id"] for r in rows)
        members = types.SimpleNamespace(client=_client)
        await edit(
            w.db, await find_draft(w.db, first), DraftEdit(revision=1, name="A edited"), w.user
        )
        await approve(w.db, members, await find_draft(w.db, second), 1, w.user)
        w.provider.plan = [[found(name="X"), found(name="Y")]]
        await w.jobs.ask(gid, w.user.id)
        await w.jobs.drain()
        left = {
            r["id"]: r
            for r in await w.db.fetchall("SELECT * FROM drafts WHERE group_id = ?", (gid,))
        }
        assert json.loads(left[first]["value"])["name"] == "A edited"
        assert left[second]["state"] == "approved"
        assert third not in left  # an untouched one is replaced, as before
    finally:
        await w.close()


async def _client(user, collection_id):
    return object()


# -- nothing is written to Homebox ---------------------------------------------------------------


async def test_no_homebox_write_without_approval(hb):
    sid, _, _, did = await seed(hb)
    hb.fake.calls.clear()
    await patch(hb, did, name="Edited", crop=[0.1, 0.1, 0.5, 0.5])
    assert (await act(hb, did, "approve", 2)).status_code == 200
    assert (await act(hb, did, "reopen", 3)).status_code == 200
    assert (await act(hb, did, "skip", 4)).status_code == 200
    assert (await act(hb, did, "reopen", 5)).status_code == 200
    await hb.client.get(f"/api/v1/sessions/{sid}/tags")
    assert [c for c in hb.fake.calls if c[0] != "GET"] == []
    assert hb.fake.posts == []


def test_approve_takes_one_draft(hb_app_routes):
    approving = [(m, p) for m, p in hb_app_routes if "approve" in p]
    approving.remove(("POST", "/api/v1/documents/{rid}/approve"))
    approving.remove(("POST", "/api/v1/tidies/{tid}/items/{iid}/approve"))  # tidy's own
    approving.remove(("POST", "/api/v1/tidies/{tid}/approve-sure"))
    assert approving == [
        ("POST", "/api/v1/drafts/{did}/approve"),
        ("POST", "/api/v1/sessions/{sid}/approve-sure"),  # only through is_sure
    ]


@pytest.fixture
async def hb_app_routes(make_client):
    from test_sessions import walk

    app, _ = await make_client()
    return [
        (m, p) for methods, p in walk(app.routes) for m in sorted(methods - {"HEAD", "OPTIONS"})
    ]


async def test_approve_body_is_only_a_revision(hb):
    schema = hb.app.openapi()
    post = schema["paths"]["/api/v1/drafts/{did}/approve"]["post"]
    ref = post["requestBody"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]
    assert set(schema["components"]["schemas"][ref]["properties"]) == {"revision"}
    assert not [
        p
        for p in schema["paths"]
        if p.endswith("/approve")
        and "{did}" not in p
        and p not in ("/api/v1/documents/{rid}/approve", "/api/v1/tidies/{tid}/items/{iid}/approve")
    ]


# -- fix round 1 ---------------------------------------------------------------------------------


async def test_approve_loses_to_a_place_cleared_mid_request(hb):
    sid, gid, _, did = await seed(hb)
    db = hb.app.state.db
    real = hb.app.state.memberships.client

    async def clearing(user, collection_id):
        await db.execute("UPDATE photo_groups SET place_id = NULL WHERE id = ?", (gid,))
        return await real(user, collection_id)

    hb.app.state.memberships.client = clearing
    r = await act(hb, did, "approve")
    assert r.status_code == 422 and code(r) == "needs_place"
    assert (await draft_row(hb, did))["state"] == "ready"


async def test_approve_loses_to_a_place_moved_mid_request(hb):
    sid, gid, _, did = await seed(hb)
    db = hb.app.state.db
    real = hb.app.state.memberships.client

    async def moving(user, collection_id):
        await db.execute("UPDATE photo_groups SET place_id = ? WHERE id = ?", (new_id(), gid))
        return await real(user, collection_id)

    hb.app.state.memberships.client = moving
    r = await act(hb, did, "approve")
    assert r.status_code == 409 and code(r) == "draft_changed"
    assert (await draft_row(hb, did))["state"] == "ready"


async def test_approve_loses_to_a_photo_deleted_mid_request(hb):
    _, _, pid, did = await seed(hb)
    db = hb.app.state.db
    real = hb.app.state.memberships.client

    async def deleting(user, collection_id):
        await db.execute(
            "UPDATE photos SET deleted_at = '2026-12-12T10:00:00Z' WHERE id = ?", (pid,)
        )
        return await real(user, collection_id)

    hb.app.state.memberships.client = deleting
    assert (await act(hb, did, "approve")).status_code == 404
    assert (await draft_row(hb, did))["state"] == "ready"


async def test_saved_draft_says_saved_not_partly(hb):
    _, _, _, did = await seed(hb)
    db = hb.app.state.db
    await db.execute("UPDATE drafts SET state = 'saved' WHERE id = ?", (did,))
    await db.execute(
        "INSERT INTO save_steps (draft_id, step, homebox_id, outcome) "
        "VALUES (?, 'create', 'x', 'done')",
        (did,),
    )
    for r in (await patch(hb, did), await act(hb, did, "skip"), await act(hb, did, "reopen")):
        assert r.status_code == 409 and code(r) == "draft_locked"
        assert "partly" not in r.json()["error"]["message"]


async def test_same_place_patch_keeps_approvals(hb):
    sid, gid, _, did = await seed(hb)
    assert (await act(hb, did, "approve")).status_code == 200
    group = await hb.app.state.db.fetchone("SELECT * FROM photo_groups WHERE id = ?", (gid,))
    r = await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}",
        json={"place_id": group["place_id"], "place_path": ["Shed", "Renamed"]},
    )
    assert r.status_code == 200
    row = await draft_row(hb, did)
    assert row["state"] == "approved" and row["revision"] == 2


async def test_moving_group_also_clears_failed_saves(hb):
    sid, gid, _, did = await seed(hb)
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = 'save_failed', approved_by = ?, problem = 'x' WHERE id = ?",
        (hb.user.id, did),
    )
    await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": new_id(), "place_path": ["Box"]}
    )
    row = await draft_row(hb, did)
    assert row["state"] == "ready" and row["approved_by"] is None and row["problem"] is None


async def test_moving_group_clears_how_it_was_approved(hb):
    sid, gid, _, did = await seed(hb)
    assert (await act(hb, did, "approve")).status_code == 200
    await hb.app.state.db.execute("UPDATE drafts SET approved_how = 'sure' WHERE id = ?", (did,))
    await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}", json={"place_id": new_id(), "place_path": ["Box"]}
    )
    row = await draft_row(hb, did)
    assert row["state"] == "ready" and row["approved_how"] is None
