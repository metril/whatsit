"""Photo clean-up: files go a set time after a session was saved, never before."""

from datetime import UTC, datetime, timedelta

from conftest import login_as, new_client
from pictures import jpeg
from shoot import add_draft, make_group, pictures_done, put_photo, shoot_one

from whatsit.cleanup import Cleaner
from whatsit.db import utcnow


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
    """No AI here: whatever the reader had queued counts as read, so its groups are done."""
    await hb.app.state.db.execute(
        "UPDATE jobs SET state = 'done', finished_at = ? WHERE state IN ('queued', 'running')",
        (utcnow(),),
    )


def on_disk(hb, pid):
    return [p for p in hb.app.state.photos.root.rglob(f"{pid}*") if p.is_file()]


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
