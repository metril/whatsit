"""Merge, split by hand and retake: what people do to drafts without leaving the sheet."""

import errno
import json

from pictures import jpeg
from shoot import add_draft, make_group, new_id, pictures_done, put_photo, shoot_one

from whatsit import photos as photos_module


async def _draft(hb, sid, gid, pid, **kw) -> str:
    return await add_draft(hb.app.state.db, sid, gid, pid, **kw)


def _merge(sid, keep, *others):
    return f"/api/v1/sessions/{sid}/merge", {
        "keep": {"id": keep, "revision": 1},
        "others": [{"id": o, "revision": 1} for o in others],
    }


async def _row(hb, did):
    return await hb.app.state.db.fetchone("SELECT * FROM drafts WHERE id = ?", (did,))


async def _shown(hb, sid) -> dict:
    r = await hb.client.get(f"/api/v1/sessions/{sid}/drafts")
    assert r.status_code == 200, r.text
    return {d["id"]: d for d in r.json()["drafts"]}


async def test_merge_fills_empty_fields_keeps_first(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    first = await _draft(hb, sid, gid, pid, name="Hammer", quantity=3)
    second = await _draft(hb, sid, gid, pid, name="Mallet", size="5 lb", quantity=9)
    await hb.app.state.db.execute(
        "UPDATE drafts SET value = json_set(value, '$.manufacturer', 'Acme') WHERE id = ?",
        (second,),
    )
    url, body = _merge(sid, first, second)
    r = await hb.client.post(url, json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["id"], d["name"], d["quantity"]) == (first, "Hammer", 3)
    assert (d["description"], d["size"], d["manufacturer"]) == ("Steel head.", "5 lb", "Acme")
    assert d["revision"] == 2 and d["state"] == "ready" and "unchecked" in d["checks"]
    assert (await _row(hb, first))["touched_at"] is not None
    assert (await _row(hb, second))["state"] == "merged"
    assert list(await _shown(hb, sid)) == [first]  # the merged one is hidden


async def test_merge_across_groups_moves_photos(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    gid2 = await make_group(hb.client, sid)
    pid2 = (await put_photo(hb.client, sid, gid2, jpeg(), seq=2)).pid
    for p in (pid, pid2):
        assert await pictures_done(hb.app, p) == "ready"
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid2, pid2, name="Mallet")
    bystander = await _draft(hb, sid, gid2, pid2, name="Saw")
    url, body = _merge(sid, keep, other)
    assert (await hb.client.post(url, json=body)).status_code == 200
    db = hb.app.state.db
    rows = await db.fetchall("SELECT id, group_id FROM photos WHERE session_id = ?", (sid,))
    assert {r["id"]: r["group_id"] for r in rows} == {pid: gid, pid2: gid}
    assert (await _row(hb, bystander))["group_id"] == gid
    assert (await _row(hb, bystander))["state"] == "ready"
    assert set(await _shown(hb, sid)) == {keep, bystander}


async def test_merge_stale_revision_changes_nothing(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid, pid, name="Mallet")
    third = await _draft(hb, sid, gid, pid, name="Saw")
    await hb.app.state.db.execute("UPDATE drafts SET revision = 2 WHERE id = ?", (third,))
    before = [dict(await _row(hb, d)) for d in (keep, other, third)]
    url, body = _merge(sid, keep, other, third)
    r = await hb.client.post(url, json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "draft_changed"
    assert [dict(await _row(hb, d)) for d in (keep, other, third)] == before


async def test_merge_refused_once_partly_saved(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid, pid, name="Mallet")
    await hb.app.state.db.execute(
        "INSERT INTO save_steps (draft_id, step, outcome) VALUES (?, 'create', 'done')",
        (other,),
    )
    url, body = _merge(sid, keep, other)
    r = await hb.client.post(url, json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "draft_locked"
    assert (await _row(hb, other))["state"] == "ready"
    assert (await _row(hb, keep))["revision"] == 1


async def test_merge_needs_distinct_drafts_of_this_session(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    keep = await _draft(hb, sid, gid, pid)
    url, body = _merge(sid, keep, keep)
    assert (await hb.client.post(url, json=body)).status_code == 422
    url, body = _merge(sid, keep, new_id())
    assert (await hb.client.post(url, json=body)).status_code == 404
    sid2, gid2, pid2, _ = await shoot_one(hb)
    foreign = await _draft(hb, sid2, gid2, pid2)
    url, body = _merge(sid, keep, foreign)
    assert (await hb.client.post(url, json=body)).status_code == 404


async def test_split_copies_without_serial_and_size(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    did = await _draft(hb, sid, gid, pid, name="Hammer", size="5 lb", quantity=4)
    await hb.app.state.db.execute(
        "UPDATE drafts SET value = json_set(value, '$.serial_number', 'SN1') WHERE id = ?", (did,)
    )
    r = await hb.client.post(f"/api/v1/drafts/{did}/split", json={"revision": 1})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["id"] != did and d["by"] == "person" and d["state"] == "ready"
    assert (d["name"], d["description"], d["quantity"]) == ("Hammer", "Steel head.", 1)
    assert (d["serial_number"], d["size"], d["group_id"], d["photo_id"]) == ("", "", gid, pid)
    assert d["checks"] == ["unchecked"]
    old = await _row(hb, did)
    assert old["revision"] == 1 and json.loads(old["value"])["serial_number"] == "SN1"
    assert list(await _shown(hb, sid)) == [did, d["id"]]  # beside it
    stale = await hb.client.post(f"/api/v1/drafts/{did}/split", json={"revision": 5})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "draft_changed"


async def test_split_fastener_needs_size(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    did = await _draft(hb, sid, gid, pid, name="Wood screw", size="#8 x 2 in")
    r = await hb.client.post(f"/api/v1/drafts/{did}/split", json={"revision": 1})
    assert r.status_code == 201 and r.json()["size"] == ""
    assert "size_needed" in r.json()["checks"]
    ap = await hb.client.post(f"/api/v1/drafts/{r.json()['id']}/approve", json={"revision": 1})
    assert ap.status_code in (409, 422)  # not approved without a size


# -- retake -----------------------------------------------------------------------------------


async def _gone(hb, pid):
    row = await hb.app.state.db.fetchone("SELECT deleted_at FROM photos WHERE id = ?", (pid,))
    return row["deleted_at"] is not None


async def test_retake_removes_old_photo_after_store(hb):
    sid, gid, old, _ = await shoot_one(hb)
    new = new_id()
    params = {"group": gid, "taken_at": "2026-12-12T10:01:00Z", "seq": 2, "replaces": old}
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{new}", params=params, content=jpeg((500, 400))
    )
    assert r.status_code == 201 and r.json()["sha256"]
    assert await _gone(hb, old) and not await _gone(hb, new)
    again = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{new}", params=params, content=jpeg((500, 400))
    )  # a retry after a lost answer
    assert again.status_code == 200


async def test_retake_failure_keeps_old_photo(hb, monkeypatch):
    sid, gid, old, _ = await shoot_one(hb)
    new = new_id()
    params = {"group": gid, "taken_at": "2026-12-12T10:01:00Z", "seq": 2, "replaces": old}

    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(photos_module._Sink, "write", full)
        r = await hb.client.put(
            f"/api/v1/sessions/{sid}/photos/{new}", params=params, content=jpeg((500, 400))
        )
    assert r.status_code == 507
    assert not await _gone(hb, old)
    db = hb.app.state.db
    real = db.execute_atomic

    async def failing(statements):
        await real(statements[:1] + [("SELECT * FROM no_such_table", ())])

    with monkeypatch.context() as m:  # the commit itself fails: nothing of it stays
        m.setattr(db, "execute_atomic", failing)
        r = await hb.client.put(
            f"/api/v1/sessions/{sid}/photos/{new}", params=params, content=jpeg((500, 400))
        )
    assert r.status_code >= 500
    assert not await _gone(hb, old)
    assert await db.fetchone("SELECT 1 FROM photos WHERE id = ?", (new,)) is None


async def test_retake_other_group_photo_refused(hb):
    sid, gid, old, _ = await shoot_one(hb)
    gid2 = await make_group(hb.client, sid)
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{new_id()}",
        params={"group": gid2, "taken_at": "2026-12-12T10:01:00Z", "seq": 2, "replaces": old},
        content=jpeg(),
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_replaces"
    assert not await _gone(hb, old)
    gone = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{new_id()}",
        params={"group": gid, "taken_at": "2026-12-12T10:01:00Z", "seq": 2, "replaces": gone},
        content=jpeg(),
    )
    assert r.status_code == 422  # no such photo


# -- review fixes -----------------------------------------------------------------------------


async def test_merged_draft_is_never_a_duplicate(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid, pid, name="Hammer")
    url, body = _merge(sid, keep, other)
    assert (await hb.client.post(url, json=body)).status_code == 200
    await hb.app.state.checker.check(keep)
    shown = (await _shown(hb, sid))[keep]
    assert shown["duplicates"] == [] and "duplicate" not in shown["checks"]


async def test_merge_refused_while_a_moved_draft_is_saving(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    gid2 = await make_group(hb.client, sid)
    pid2 = (await put_photo(hb.client, sid, gid2, jpeg(), seq=2)).pid
    for p in (pid, pid2):
        assert await pictures_done(hb.app, p) == "ready"
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid2, pid2, name="Mallet")
    busy = await _draft(hb, sid, gid2, pid2, name="Saw")
    await hb.app.state.db.execute("UPDATE drafts SET state = 'saving' WHERE id = ?", (busy,))
    url, body = _merge(sid, keep, other)
    r = await hb.client.post(url, json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "draft_locked"
    assert (await _row(hb, busy))["group_id"] == gid2
    assert (await _row(hb, other))["state"] == "ready"
    assert (await _row(hb, keep))["revision"] == 1


async def test_merge_refused_for_a_draft_that_is_not_open(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    keep = await _draft(hb, sid, gid, pid, name="Hammer")
    other = await _draft(hb, sid, gid, pid, name="Mallet")
    for state in ("saved", "skipped"):
        await hb.app.state.db.execute("UPDATE drafts SET state = ? WHERE id = ?", (state, other))
        url, body = _merge(sid, keep, other)
        r = await hb.client.post(url, json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "draft_locked"


async def test_retake_refuses_a_deleted_photo_and_itself(hb):
    sid, gid, old, _ = await shoot_one(hb)
    params = {"group": gid, "taken_at": "2026-12-12T10:01:00Z", "seq": 2}
    me = new_id()
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{me}", params={**params, "replaces": me}, content=jpeg()
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_replaces"
    assert (await hb.client.delete(f"/api/v1/photos/{old}")).status_code == 204
    r = await hb.client.put(
        f"/api/v1/sessions/{sid}/photos/{new_id()}",
        params={**params, "replaces": old},
        content=jpeg(),
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_replaces"
