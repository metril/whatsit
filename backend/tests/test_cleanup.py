"""Photo clean-up: files go a set time after a session was saved, never before."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import login_as, new_client
from pictures import jpeg
from shoot import add_draft, make_group, pictures_done, put_photo, shoot_one

from whatsit.cleanup import GUARD, Cleaner
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable, NewItem
from whatsit.saving import snapshot
from whatsit.sessions import find_draft, find_photo
from whatsit.undo import undo


def cleaner(hb, days_later: float = 0) -> Cleaner:
    return Cleaner(hb.app.state, clock=lambda: datetime.now(UTC) + timedelta(days=days_later))


async def saved_session(hb, *, state="saved"):
    """A session with one shot photo and one draft in `state`: (session, group, photo, draft)."""
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    did = await add_draft(hb.app.state.db, sid, gid, pid)
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = ?, saved_at = ? WHERE id = ?",
        (state, utcnow() if state == "saved" else None, did),
    )
    await finish_reading(hb)
    return sid, gid, pid, did


async def finish_reading(hb):
    """No AI here: whatever the reader had queued counts as read, so its groups are done. The
    reader is stopped and told of every group first: a picture turns ready before its hook queues
    the read, and a read queued after this would leave its group unread."""
    jobs = hb.app.state.jobs
    await jobs.stop()
    for g in await hb.app.state.db.fetchall("SELECT id FROM photo_groups"):
        await jobs.touch(g["id"])
    await hb.app.state.db.execute(
        "UPDATE jobs SET state = 'done', finished_at = ? WHERE state IN ('queued', 'running')",
        (utcnow(),),
    )


def on_disk(hb, pid):
    return [
        p
        for root in (hb.app.state.photos.root, hb.app.state.photos.cache)
        for p in root.rglob(f"{pid}*")
        if p.is_file()
    ]


async def purged(hb, pid):
    row = await hb.app.state.db.fetchone("SELECT purged_at FROM photos WHERE id = ?", (pid,))
    return row["purged_at"] is not None


async def test_photos_go_30_days_after_save(hb):
    _, _, pid, _ = await saved_session(hb)
    assert await cleaner(hb, 29).sweep() == 0
    assert len(on_disk(hb, pid)) == 3 and not await purged(hb, pid)
    assert await cleaner(hb, 31).sweep() == 1
    assert on_disk(hb, pid) == [] and await purged(hb, pid)
    assert await cleaner(hb, 32).sweep() == 0


async def test_unsaved_session_keeps_photos(hb):
    for state in ("ready", "approved", "saving", "save_failed"):
        _, _, pid, _ = await saved_session(hb, state=state)
        await cleaner(hb, 400).sweep()
        assert len(on_disk(hb, pid)) == 3 and not await purged(hb, pid), state
    # a skipped draft alone is not a saved session either
    _, _, pid, _ = await saved_session(hb, state="skipped")
    await cleaner(hb, 400).sweep()
    assert not await purged(hb, pid)


async def test_unread_group_keeps_session_photos(hb):
    sid, _, pid, _ = await saved_session(hb)
    gid2 = await make_group(hb.client, sid)
    r = await put_photo(hb.client, sid, gid2, jpeg(), seq=2)
    assert await pictures_done(hb.app, r.pid) == "ready"
    await cleaner(hb, 400).sweep()
    assert not await purged(hb, pid) and not await purged(hb, r.pid)


async def test_new_photo_restarts_the_count(hb):
    sid, gid, pid, did = await saved_session(hb)
    r = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
    assert await pictures_done(hb.app, r.pid) == "ready"
    await finish_reading(hb)
    await hb.app.state.db.execute(
        "UPDATE drafts SET saved_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), did),
    )
    await hb.app.state.db.execute(
        "UPDATE photos SET uploaded_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), pid),
    )
    # the second photo is new, so the session is not saved until it is read; give it a draft
    await add_draft(hb.app.state.db, sid, gid, r.pid)
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = 'saved', saved_at = ? WHERE photo_id = ?", (utcnow(), r.pid)
    )
    assert await cleaner(hb, 5).sweep() == 0
    assert await cleaner(hb, 31).sweep() == 2


async def test_keep_days_setting_applies(hb):
    _, _, pid, _ = await saved_session(hb)
    await hb.app.state.settings.update({"photo_keep_days": 1})
    assert await cleaner(hb, 0.5).sweep() == 0
    assert await cleaner(hb, 1.5).sweep() == 1
    assert await purged(hb, pid)


async def test_deleted_photo_goes_after_keep_days(hb):
    _, _, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    assert await cleaner(hb, 29).sweep() == 0
    assert await cleaner(hb, 31).sweep() == 1
    assert on_disk(hb, pid) == [] and await purged(hb, pid)


async def test_deleted_photo_with_unsaved_draft_is_kept(hb):
    sid, gid, pid, did = await saved_session(hb, state="approved")
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    assert await cleaner(hb, 400).sweep() == 0
    assert not await purged(hb, pid)


async def test_purged_photo_answers_410(hb):
    sid, _, pid, _ = await saved_session(hb)
    await cleaner(hb, 31).sweep()
    for size in ("view", "thumb"):
        r = await hb.client.get(f"/api/v1/photos/{pid}/image", params={"size": size})
        assert r.status_code == 410 and r.json()["error"]["code"] == "photo_removed"
    row = await hb.app.state.db.fetchone("SELECT state FROM photos WHERE id = ?", (pid,))
    assert row["state"] == "ready" and on_disk(hb, pid) == []


async def test_purged_group_cannot_be_read(hb):
    _, gid, pid, _ = await saved_session(hb)
    assert await hb.app.state.jobs.readable(gid) == 1
    await cleaner(hb, 31).sweep()
    assert await hb.app.state.jobs.readable(gid) == 0


async def test_keep_days_needs_admin_and_range(hb):
    r = await hb.client.put("/api/v1/settings", json={"photo_keep_days": 10})
    assert r.status_code == 403
    admin = new_client(hb.app)
    await login_as(admin, admin=True)
    for bad in (0, -1, 4000, 1.5, "x"):
        r = await admin.put("/api/v1/settings", json={"photo_keep_days": bad})
        assert r.status_code == 422, bad
    r = await admin.put("/api/v1/settings", json={"photo_keep_days": 10})
    assert r.status_code == 200 and r.json()["photo_keep_days"] == 10
    r = await admin.put("/api/v1/settings", json={"photo_keep_days": None})
    assert r.json()["photo_keep_days"] == 30
    await admin.aclose()


async def test_purged_photo_is_not_missing_and_not_remade_by_a_retry(hb, caplog):
    sid, gid, pid, _ = await saved_session(hb)
    await cleaner(hb, 31).sweep()
    caplog.clear()
    await hb.app.state.photos.recover()
    assert "no original on disk" not in caplog.text
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert r.status_code in (200, 201)
    assert on_disk(hb, pid) == []


async def test_interrupted_purge_finishes_on_the_next_sweep(hb, monkeypatch):
    sid, gid, pid, _ = await saved_session(hb)
    r = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
    assert await pictures_done(hb.app, r.pid) == "ready"
    await finish_reading(hb)
    await hb.app.state.db.execute(
        "UPDATE photos SET uploaded_at = ? WHERE session_id = ?", (utcnow(), sid)
    )
    await add_draft(hb.app.state.db, sid, gid, r.pid)
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = 'saved', saved_at = ? WHERE photo_id = ?", (utcnow(), r.pid)
    )
    store = hb.app.state.photos
    real = store.thread

    async def dying(fn, *a):
        if getattr(fn, "__name__", "") == "_unlink_all":
            raise OSError("killed")
        return await real(fn, *a)

    monkeypatch.setattr(store, "thread", dying)
    try:
        await cleaner(hb, 31).sweep()
    except OSError:
        pass
    monkeypatch.undo()
    # every photo of the session was marked together; files are left over
    assert await purged(hb, pid) and await purged(hb, r.pid)
    assert on_disk(hb, pid) and on_disk(hb, r.pid)
    jobs_before = await hb.app.state.db.fetchone("SELECT COUNT(*) AS n FROM jobs")
    await cleaner(hb, 31).sweep()
    assert on_disk(hb, pid) == [] and on_disk(hb, r.pid) == []
    jobs_after = await hb.app.state.db.fetchone("SELECT COUNT(*) AS n FROM jobs")
    assert jobs_after["n"] == jobs_before["n"]


async def test_start_up_finishes_purges_and_is_quiet(hb, caplog):
    _, _, pid, _ = await saved_session(hb)
    await hb.app.state.db.execute("UPDATE photos SET purged_at = ?", (utcnow(),))
    assert on_disk(hb, pid)
    caplog.clear()
    await hb.app.state.photos.recover()
    assert on_disk(hb, pid) == []
    assert "no record" not in caplog.text


async def test_start_up_survives_a_file_it_cannot_delete(hb, monkeypatch, caplog):
    _, _, pid, _ = await saved_session(hb)
    await hb.app.state.db.execute("UPDATE photos SET purged_at = ?", (utcnow(),))
    store = hb.app.state.photos
    real = store.thread

    async def refusing(fn, *a):
        if getattr(fn, "__name__", "") == "_unlink_all":
            raise PermissionError("no")
        return await real(fn, *a)

    monkeypatch.setattr(store, "thread", refusing)
    await store.recover()
    assert "could not delete" in caplog.text


async def test_retry_of_a_purged_photo_with_other_bytes_is_refused(hb):
    sid, gid, pid, _ = await saved_session(hb)
    await cleaner(hb, 31).sweep()
    other = jpeg((500, 500))
    r = await put_photo(hb.client, sid, gid, other, pid=pid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "photo_conflict"


async def test_unsaved_draft_keeps_photos_whatever_the_view_shows(hb):
    sid, gid, pid, _ = await saved_session(hb)
    r = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
    assert await pictures_done(hb.app, r.pid) == "ready"
    await finish_reading(hb)
    await add_draft(hb.app.state.db, sid, gid, r.pid)  # open, and its photo is then deleted
    await hb.client.delete(f"/api/v1/photos/{r.pid}")
    await hb.app.state.db.execute(
        "UPDATE drafts SET state = 'approved' WHERE photo_id = ?", (r.pid,)
    )
    await cleaner(hb, 400).sweep()
    assert not await purged(hb, pid)


async def test_deleted_then_purged_photo_says_so_neutrally(hb):
    _, _, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    await hb.client.delete(f"/api/v1/photos/{pid}")
    await cleaner(hb, 31).sweep()
    r = await hb.client.get(f"/api/v1/photos/{pid}/image")
    assert r.status_code == 410 and "Homebox" not in r.json()["error"]["message"]
    r = await hb.client.post(f"/api/v1/photos/{pid}/restore")
    assert r.status_code == 410 and "Homebox" not in r.json()["error"]["message"]


async def undoable(hb):
    """A saved session whose draft made an item in Homebox: (photo id, draft id, item id)."""
    _, _, pid, did = await saved_session(hb)
    db = hb.app.state.db
    client = await hb.app.state.memberships.client(hb.user, hb.collection)
    place = hb.fake.place("Shed")
    hb.fake.trees[hb.collection].append(place)
    item_id = await client.create_item(NewItem("Hammer", "", 1, place["id"], "", "", []))
    now = utcnow()
    await db.execute(
        "UPDATE drafts SET homebox_id = ?, saved_item = ?, saved_at = ? WHERE id = ?",
        (item_id, json.dumps(snapshot(await client.item(item_id))), now, did),
    )
    await db.execute(
        "INSERT INTO save_steps (draft_id, step, outcome, finished_at) "
        "VALUES (?, 'create', 'done', ?)",
        (did, now),
    )
    return pid, did, item_id


async def take_back(hb, did, *, anyway=False):
    row = await find_draft(hb.app.state.db, did)
    return await undo(hb.app.state.db, hb.app.state.memberships, row, row.revision, anyway, hb.user)


async def test_cleanup_during_undo_keeps_photos(hb, monkeypatch):
    pid, did, _ = await undoable(hb)
    real = HomeboxClient.delete_item
    swept = []

    async def sweeping(self, item_id):
        swept.append(await cleaner(hb, 31).sweep())
        return await real(self, item_id)

    monkeypatch.setattr(HomeboxClient, "delete_item", sweeping)
    out = await take_back(hb, did)
    assert swept == [0] and out.state == "ready"
    assert len(on_disk(hb, pid)) == 3 and not await purged(hb, pid)
    row = await hb.app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] is None


async def test_undo_after_purge_claim_is_refused_and_item_kept(hb):
    _, did, item_id = await undoable(hb)
    assert await cleaner(hb, 31).sweep() == 1
    hb.fake.calls.clear()
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert (e.value.status, e.value.code) == (422, "cannot_undo")
    assert [c for c in hb.fake.calls if c[0] == "DELETE"] == []
    assert item_id in hb.fake.items[hb.collection]


async def test_purge_skips_guarded_rows_files_stay(hb):
    pid, did, _ = await undoable(hb)
    db = hb.app.state.db
    store = hb.app.state.photos
    guard = GUARD
    row = await find_photo(db, pid)
    await db.execute("UPDATE drafts SET undoing_at = ? WHERE id = ?", (utcnow(), did))
    await store.purge([row], guard=guard)
    assert not await purged(hb, pid) and len(on_disk(hb, pid)) == 3
    await db.execute("UPDATE drafts SET undoing_at = NULL WHERE id = ?", (did,))
    await store.purge([row], guard=guard)
    assert await purged(hb, pid) and on_disk(hb, pid) == []


async def test_failed_undo_releases_claim(hb):
    pid, did, item_id = await undoable(hb)
    hb.fake.items[hb.collection][item_id]["name"] = "Mallet"
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert (e.value.status, e.value.code) == (409, "item_changed")
    row = await hb.app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] is None
    assert await cleaner(hb, 31).sweep() == 1 and await purged(hb, pid)


async def test_sweep_between_precheck_and_claim_refuses_undo(hb, monkeypatch):
    pid, did, item_id = await undoable(hb)
    db = hb.app.state.db
    real = type(db).fetchone
    swept = []

    async def racing(self, sql, params=()):
        if sql.startswith("UPDATE drafts AS d SET undoing_at") and not swept:
            swept.append(await cleaner(hb, 31).sweep())
        return await real(self, sql, params)

    monkeypatch.setattr(type(db), "fetchone", racing)
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert swept == [1] and (e.value.status, e.value.code) == (422, "cannot_undo")
    assert [c for c in hb.fake.calls if c[0] == "DELETE"] == []
    assert item_id in hb.fake.items[hb.collection]


async def test_two_undos_at_once_one_wins(hb, monkeypatch):
    _, did, _ = await undoable(hb)
    real = HomeboxClient.delete_item
    second = []

    async def second_one(self, item_id):
        with pytest.raises(ApiError) as e:
            await take_back(hb, did)
        second.append(e.value)
        return await real(self, item_id)

    monkeypatch.setattr(HomeboxClient, "delete_item", second_one)
    hb.fake.calls.clear()
    await take_back(hb, did)
    assert len([c for c in hb.fake.calls if c[0] == "DELETE"]) == 1
    assert (second[0].status, second[0].code) == (409, "undo_running")
    assert "being taken back" in second[0].message


async def test_lost_final_update_keeps_the_claim_so_photos_stay(hb, monkeypatch):
    pid, did, _ = await undoable(hb)
    real = HomeboxClient.delete_item

    async def then_moved(self, item_id):
        await real(self, item_id)
        await hb.app.state.db.execute("UPDATE drafts SET state = 'skipped' WHERE id = ?", (did,))

    monkeypatch.setattr(HomeboxClient, "delete_item", then_moved)
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert e.value.code == "undo_incomplete"
    assert await cleaner(hb, 31).sweep() == 0 and not await purged(hb, pid)


async def test_unfinished_undo_keeps_its_claim_across_a_restart(hb, make_client):
    pid, did, _ = await undoable(hb)
    db = hb.app.state.db
    await db.execute(
        "UPDATE drafts SET state = 'skipped', undoing_at = ? WHERE id = ?", (utcnow(), did)
    )
    app, _ = await make_client()  # a restart
    row = await app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] is not None
    assert (
        await Cleaner(app.state, clock=lambda: datetime.now(UTC) + timedelta(days=31)).sweep() == 0
    )
    assert len(on_disk(hb, pid)) == 3


LONG_AGO = "2020-01-01T00:00:00.000000Z"


async def claimed_long_ago(hb):
    """A crash after the delete: the item is gone, the draft is still saved and claimed."""
    pid, did, item_id = await undoable(hb)
    await hb.app.state.db.execute("UPDATE drafts SET undoing_at = ? WHERE id = ?", (LONG_AGO, did))
    return pid, did, item_id


async def test_crash_after_delete_then_restart_keeps_photos_and_retry_finishes(hb, make_client):
    pid, did, item_id = await claimed_long_ago(hb)
    del hb.fake.items[hb.collection][item_id]
    app, _ = await make_client()  # a restart
    row = await app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] == LONG_AGO
    later = datetime.now(UTC) + timedelta(days=400)
    assert await Cleaner(app.state, clock=lambda: later).sweep() == 0
    assert len(on_disk(hb, pid)) == 3 and not await purged(hb, pid)
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert (e.value.code, e.value.message) == (
        "undo_incomplete",
        "Taken out of Homebox. Its photos are kept here.",
    )
    row = await app.state.db.fetchone("SELECT state, undoing_at FROM drafts WHERE id = ?", (did,))
    assert (row["state"], row["undoing_at"]) == ("ready", None)
    assert not await purged(hb, pid)


async def test_takeover_undoes_normally_when_the_item_exists(hb):
    _, did, item_id = await claimed_long_ago(hb)
    hb.fake.calls.clear()
    out = await take_back(hb, did)
    assert out.state == "ready"
    assert len([c for c in hb.fake.calls if c[0] == "DELETE"]) == 1
    assert item_id not in hb.fake.items[hb.collection]


async def test_fresh_claim_is_not_taken_over(hb):
    _, did, item_id = await undoable(hb)
    await hb.app.state.db.execute("UPDATE drafts SET undoing_at = ?", (utcnow(),))
    hb.fake.calls.clear()
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert (e.value.status, e.value.code) == (409, "undo_running")
    assert [c for c in hb.fake.calls if c[0] == "DELETE"] == []
    assert item_id in hb.fake.items[hb.collection]


async def test_takeover_that_cannot_read_homebox_keeps_the_claim(hb, monkeypatch):
    pid, did, _ = await claimed_long_ago(hb)

    async def down(self, item_id):
        raise HomeboxUnavailable("down")

    monkeypatch.setattr(HomeboxClient, "item", down)
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert e.value.status == 503
    row = await hb.app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] is not None
    assert await cleaner(hb, 400).sweep() == 0


async def test_takeover_that_finds_the_item_changed_gives_back_its_claim(hb):
    _, did, item_id = await claimed_long_ago(hb)
    hb.fake.items[hb.collection][item_id]["name"] = "Mallet"
    with pytest.raises(ApiError) as e:
        await take_back(hb, did)
    assert (e.value.status, e.value.code) == (409, "item_changed")
    row = await hb.app.state.db.fetchone("SELECT undoing_at FROM drafts WHERE id = ?", (did,))
    assert row["undoing_at"] is None


async def test_delete_that_timed_out_after_it_went_through_keeps_its_claim(hb, monkeypatch):
    from whatsit.homebox_client import HomeboxUnavailable

    pid, did, item_id = await undoable(hb)
    real = HomeboxClient.delete_item

    async def lost_answer(self, item):
        await real(self, item)
        raise HomeboxUnavailable("timeout", maybe_done=True)

    monkeypatch.setattr(HomeboxClient, "delete_item", lost_answer)
    with pytest.raises(ApiError):
        await take_back(hb, did)
    row = await hb.app.state.db.fetchone(
        "SELECT state, undoing_at FROM drafts WHERE id = ?", (did,)
    )
    assert row["state"] == "saved" and row["undoing_at"] is not None
    assert await cleaner(hb, 31).sweep() == 0 and not await purged(hb, pid)


async def test_final_undo_statements_land_together_or_not_at_all(hb):
    _, did, _ = await undoable(hb)
    db = hb.app.state.db
    await db.execute(
        "INSERT INTO labels (id, draft_id, session_id, state, created_at) "
        "SELECT 'l1', id, session_id, 'ready', 'now' FROM drafts WHERE id = ?",
        (did,),
    )
    await db.execute(
        "CREATE TRIGGER nope BEFORE DELETE ON labels BEGIN SELECT RAISE(ABORT, 'no'); END"
    )
    with pytest.raises(Exception):  # noqa: B017
        await take_back(hb, did)
    row = await db.fetchone("SELECT state FROM drafts WHERE id = ?", (did,))
    assert row["state"] == "saved"
    assert await db.fetchone("SELECT 1 FROM save_steps WHERE draft_id = ?", (did,)) is not None
