"""Batch AI: photos of a shoot are held until Finish, Read now or the switch, then read at once."""

from datetime import UTC, datetime

from conftest import connect_other
from jobs_kit import Clock, Fake, found
from label_kit import connect_labelmaker, saved_item
from pictures import jpeg
from shoot import make_group, new_id, pictures_done, put_photo, second_person, start

from whatsit.jobs import IDLE_S, Jobs
from whatsit.label_request import want_label


async def own(hb, provider=None):
    """Take the worker over: a fake clock, a fake AI, and no loop of its own."""
    app = hb.app
    await app.state.jobs.stop()
    await app.state.settings.update({"ai_send_tags": False})
    jobs = Jobs(app.state, clock=Clock(datetime.now(UTC)), rng=lambda: 0.5)
    app.state.jobs = jobs
    app.state.pictures.on_ready[:] = [jobs.on_photo_ready]
    app.state.ai._provider_for = lambda values: provider or Fake([found()])
    return jobs


async def batch_shoot(hb, *, mode="batch"):
    sid = await start(hb.client, hb.collection)
    if mode:
        r = await hb.client.put(f"/api/v1/sessions/{sid}/ai-mode", json={"mode": mode})
        assert r.status_code == 200, r.text
    return sid


async def photo(hb, sid, seq=1):
    gid = await make_group(hb.client, sid)
    r = await put_photo(hb.client, sid, gid, jpeg(), seq=seq)
    assert await pictures_done(hb.app, r.pid) == "ready"
    return gid


async def state_of(hb, sid, gid):
    return (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["groups"][gid]["state"]


async def test_a_new_shoot_copies_the_default_and_old_ones_stay(hb):
    first = await start(hb.client, hb.collection)
    assert (await hb.client.get(f"/api/v1/sessions/{first}")).json()["ai_mode"] == "continuous"
    settings = hb.app.state.settings
    await settings.update({"ai_mode": "batch"})
    second = await start(hb.client, hb.collection)
    assert (await hb.client.get(f"/api/v1/sessions/{second}")).json()["ai_mode"] == "batch"
    assert (await hb.client.get(f"/api/v1/sessions/{first}")).json()["ai_mode"] == "continuous"
    await settings.update({"ai_mode": None})
    assert settings.get().ai_mode == "continuous"


async def test_the_switch_is_checked_and_closed_to_outsiders(hb):
    sid = await batch_shoot(hb, mode=None)
    for body in ({"mode": "slow"}, {}, {"mode": "batch", "x": 1}):
        r = await hb.client.put(f"/api/v1/sessions/{sid}/ai-mode", json=body)
        assert r.status_code == 422
    assert (
        await hb.client.put(f"/api/v1/sessions/{new_id()}/ai-mode", json={"mode": "batch"})
    ).status_code == 404
    outsider, _ = await connect_other(hb, "eve-key-0003")
    r = await outsider.put(f"/api/v1/sessions/{sid}/ai-mode", json={"mode": "batch"})
    assert r.status_code == 404
    bea, _ = await second_person(hb)
    r = await bea.put(f"/api/v1/sessions/{sid}/ai-mode", json={"mode": "batch"})
    assert r.status_code == 200 and r.json()["ai_mode"] == "batch"


async def test_photos_are_held_while_the_shoot_is_open(hb):
    provider = Fake([found()])
    jobs = await own(hb, provider)
    sid = await batch_shoot(hb)
    gid = await photo(hb, sid)
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 0 and await state_of(hb, sid, gid) == "held"
    await jobs.drain()
    assert provider.calls == 0


async def test_finish_reads_what_was_held_and_late_photos_as_usual(hb):
    provider = Fake([found()])
    jobs = await own(hb, provider)
    sid = await batch_shoot(hb)
    one, two = await photo(hb, sid), await photo(hb, sid, seq=2)
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 0
    r = await hb.client.patch(f"/api/v1/sessions/{sid}", json={"finished": True})
    assert r.status_code == 200
    await jobs.drain()
    assert provider.calls == 2
    assert await state_of(hb, sid, one) == "done" and await state_of(hb, sid, two) == "done"
    late = await photo(hb, sid, seq=3)  # a photo after Finish is read as usual
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 3 and await state_of(hb, sid, late) == "done"
    await hb.client.patch(f"/api/v1/sessions/{sid}", json={"finished": False})
    again = await photo(hb, sid, seq=4)  # reopened: held again
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 3 and await state_of(hb, sid, again) == "held"


async def test_read_now_reads_held_groups(hb):
    provider = Fake([found()])
    jobs = await own(hb, provider)
    sid = await batch_shoot(hb)
    gid = await photo(hb, sid)
    assert (await hb.client.post(f"/api/v1/sessions/{sid}/recognise")).status_code == 202
    await jobs.drain()
    assert provider.calls == 1 and await state_of(hb, sid, gid) == "done"


async def test_switching_to_continuous_releases_the_hold(hb):
    provider = Fake([found()])
    jobs = await own(hb, provider)
    sid = await batch_shoot(hb)
    await photo(hb, sid)
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 0
    r = await hb.client.put(f"/api/v1/sessions/{sid}/ai-mode", json={"mode": "continuous"})
    assert r.json()["ai_mode"] == "continuous"
    await jobs.drain()
    assert provider.calls == 1


async def test_a_hold_does_not_block_other_shoots_or_spin_the_worker(hb):
    provider = Fake([found()])
    jobs = await own(hb, provider)
    held = await batch_shoot(hb)
    await photo(hb, held)
    open_ = await batch_shoot(hb, mode="continuous")
    gid = await photo(hb, open_)
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 1 and await state_of(hb, open_, gid) == "done"
    await hb.app.state.db.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00.000000Z'")
    assert await jobs._delay(jobs._clock()) >= IDLE_S - 1  # a held job is no reason to wake


async def test_the_hold_survives_a_restart_and_labels_still_run(hb):
    await connect_labelmaker(hb)
    provider = Fake([found()])
    jobs = await own(hb, provider)
    sid = await batch_shoot(hb)
    gid = await photo(hb, sid)
    did = await saved_item(hb, sid)
    jobs._clock.advance(60)
    await jobs.drain()
    assert provider.calls == 0 and await state_of(hb, sid, gid) == "held"
    await jobs.stop()
    again = Jobs(hb.app.state, clock=Clock(datetime.now(UTC)), rng=lambda: 0.5)
    hb.app.state.jobs = again
    await again.recover()
    again._clock.advance(60)
    await again.drain()
    assert provider.calls == 0 and await state_of(hb, sid, gid) == "held"
    drow = await hb.app.state.db.fetchone("SELECT * FROM drafts WHERE id = ?", (did,))
    await want_label(hb.app.state.db, again, drow, hb.user.id)
    await again.drain()
    db = hb.app.state.db
    label = await db.fetchone("SELECT state FROM jobs WHERE kind = 'label'")
    assert provider.calls >= 1 and label["state"] != "queued"  # the design ran
    held = await db.fetchall("SELECT 1 FROM jobs WHERE kind = 'recognise' AND state = 'queued'")
    assert len(held) == 1  # the reading did not
    assert await state_of(hb, sid, gid) == "held"
