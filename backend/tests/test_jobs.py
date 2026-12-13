"""The worker: when a group is read, how often, and what happens when the AI or the world
misbehaves. A fake clock and a fake AI, so nothing really waits."""

import asyncio
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jobs_kit import HANG, SESSION, Fake, World, found

from whatsit.ai.types import AiError

HERE = Path(__file__).parent


@pytest.fixture
async def make(tmp_path):
    made = []

    async def build(provider=None, **kw):
        world = await World.open(tmp_path / f"w{len(made)}.db", provider, **kw)
        made.append(world)
        return world

    yield build
    for world in made:
        await world.close()


async def settle(world, seconds=0.0):
    world.clock.advance(seconds)
    await world.jobs.drain()


async def test_ai_drafts_start_unchecked(make):
    w = await make()
    gid = await w.shot()
    await settle(w, 7)
    _, drafts = await w.drafts(gid)
    assert [d.checks for d in drafts] == [["unchecked"]]


# -- when a group is read ------------------------------------------------------------------------


async def test_group_is_read_once_after_six_seconds(make):
    w = await make()
    gid = await w.shot()
    await settle(w, 5.9)
    assert w.provider.calls == 0
    await settle(w, 0.2)
    assert w.provider.calls == 1
    group, drafts = await w.drafts(gid)
    assert group.state == "done" and [d.name for d in drafts] == ["Hammer"] and not group.stale


async def test_a_burst_of_ten_photos_is_not_ten_reads(make):
    w = await make()
    gid = await w.group()
    for _ in range(10):
        await w.photo(gid)
        await w.jobs.touch(gid)
        w.clock.advance(1)
        await w.jobs.drain()
    assert w.provider.calls == 0
    assert (await w.states(gid)).count("queued") == 1
    await settle(w, 7)
    assert w.provider.calls == 1
    assert w.provider.images == [6]  # the first six, in order
    group, _ = await w.drafts(gid)
    assert group.photos_read == 6


async def test_each_earlier_read_doubles_the_wait_up_to_a_minute(make):
    w = await make()
    gid = await w.shot()
    waits = []
    for _ in range(6):
        await settle(w, 61)  # read
        await w.photo(gid)
        await w.jobs.touch(gid)
        queued = await w.job(gid, "queued")
        made = datetime.fromisoformat(queued["created_at"])
        waits.append((datetime.fromisoformat(queued["run_after"]) - made).total_seconds())
    assert waits == [12, 24, 48, 60, 60, 60]


async def test_a_wait_after_a_delete_is_at_least_twelve_seconds(make):
    w = await make()
    gid = await w.shot(photos=2)  # not read yet: the usual wait is 6 s
    gone = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq"))["id"]
    await w.delete(gone)
    await w.jobs.touch(gid)
    queued = await w.job(gid, "queued")
    due = datetime.fromisoformat(queued["run_after"])
    assert (due - w.clock()).total_seconds() >= 12


async def test_a_changed_set_of_photos_is_a_new_version_even_with_the_same_count(make):
    w = await make()
    gid = await w.shot(photos=2)
    await settle(w, 7)
    assert w.provider.calls == 1
    gone = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq"))["id"]
    await w.delete(gone)
    await w.photo(gid)  # two photos again, but not the same two
    await w.jobs.touch(gid)
    assert (await w.states(gid))[-1] == "queued"
    await settle(w, 13)
    assert w.provider.calls == 2


async def test_restoring_a_photo_after_the_deleted_version_was_read_reads_again(make):
    w = await make(Fake([found(name="Both", photo=1)], [found(name="Rest", photo=1)]))
    gid = await w.shot(photos=2)
    await settle(w, 7)
    gone = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq"))["id"]
    await w.delete(gone)
    await w.jobs.touch(gid)
    await settle(w, 30)  # the version without it is read, and replaces the first drafts
    assert [d.name for d in (await w.drafts(gid))[1]] == ["Rest"]
    w.provider.plan = [[found(name="Both")]]
    await w.restore(gone)
    await w.jobs.touch(gid)
    group, _ = await w.drafts(gid)
    assert group.state == "waiting"  # never "done" with nothing
    await settle(w, 30)
    group, drafts = await w.drafts(gid)
    assert group.state == "done" and [d.name for d in drafts] == ["Both"]


async def test_a_persons_tap_survives_a_photo_arriving(make):
    w = await make()
    old = await w.shot(days_old=10)
    await w.jobs.ask(old, w.user.id)
    await w.photo(old)
    await w.jobs.touch(old)  # a new photo is ready: the tap is not forgotten
    live = await w.job(old, "queued")
    assert live is not None and live["asked"] == 1
    await settle(w, 7)
    assert w.provider.calls == 1 and (await w.drafts(old))[0].state == "done"
    young = await w.shot()
    await w.jobs.ask(young, w.user.id)
    await w.photo(young)
    await w.jobs.touch(young)
    assert (await w.job(young, "queued"))["asked"] == 1


async def test_a_job_whose_group_grew_old_is_not_started(make):
    w = await make(monthly_limit_usd=0)
    gid = await w.shot()
    await settle(w, 7)
    w.cfg.change(monthly_limit_usd=None)
    w.jobs.wake()
    w.clock.advance(8 * 86400)
    await w.jobs.drain()
    assert w.provider.calls == 0 and await w.states(gid) == ["queued"]


async def test_two_workers_cannot_take_one_job(make):
    from whatsit.jobs import Jobs

    w = await make()
    await w.shot()
    other = Jobs(w.state, clock=w.clock, rng=lambda: 0.5)
    w.clock.advance(7)
    await asyncio.gather(w.jobs.tick(), other.tick())
    await w.jobs.drain()
    await other.drain()
    assert w.provider.calls == 1


async def test_a_job_a_person_made_pointless_is_not_run(make):
    from whatsit.drafts import add_by_hand
    from whatsit.sessions import find_group

    w = await make()
    gid = await w.shot()
    await add_by_hand(w.db, await find_group(w.db, gid), "Mine", 1)  # no touch told the worker
    w.jobs._next_sweep = w.clock() + timedelta(days=1)  # nor did a sweep
    await settle(w, 7)
    assert w.provider.calls == 0 and await w.states(gid) == ["superseded"]


async def test_superseded_jobs_that_never_ran_do_not_pile_up(make):
    w = await make()
    gid = await w.group()
    for _ in range(10):
        await w.photo(gid)
        await w.jobs.touch(gid)
    assert await w.states(gid) == ["queued"]


async def test_never_more_than_three_at_once(make):
    w = await make(Fake())
    w.provider.hold = asyncio.Event()
    for _ in range(8):
        await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(3)
    await w.jobs.tick()
    assert w.provider.active == 3
    w.provider.hold.set()
    await w.jobs.drain()
    assert w.provider.peak == 3 and w.provider.calls == 8


async def test_one_at_once_for_ollama(make):
    w = await make(Fake(at_once=1))
    w.provider.hold = asyncio.Event()
    for _ in range(3):
        await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    await w.jobs.tick()
    assert w.provider.active == 1
    w.provider.hold.set()
    await w.jobs.drain()
    assert w.provider.peak == 1 and w.provider.calls == 3


async def test_never_two_live_jobs_for_one_group(make):
    w = await make()
    gid = await w.shot()
    await asyncio.gather(*[w.jobs.touch(gid) for _ in range(10)], w.jobs.ask(gid, w.user.id))
    live = [s for s in await w.states(gid) if s in ("queued", "running")]
    assert len(live) == 1
    with pytest.raises(sqlite3.IntegrityError):
        await w.db.execute(
            "INSERT INTO jobs (id, kind, group_id, version, state, created_at) "
            "VALUES ('x', 'recognise', ?, 1, 'queued', 'now')",
            (gid,),
        )


async def test_newer_photo_drops_the_old_answer(make):
    w = await make(Fake([found(name="Old")]))
    w.provider.hold = asyncio.Event()
    gid = await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    await w.photo(gid)
    await w.jobs.touch(gid)  # the running job is not cancelled: it is paid for
    w.provider.plan = [[found(name="New")]]
    w.provider.hold.set()
    await w.jobs.drain()
    assert (await w.drafts(gid))[1] == []  # the old answer was dropped
    await settle(w, 13)
    _, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["New"]
    assert await w.states(gid) == ["superseded", "done"]
    assert await w.usage() == ["settled", "settled"]  # the dropped answer's cost is kept


# -- what comes out ------------------------------------------------------------------------------


async def test_several_items_from_one_photo(make):
    w = await make(Fake([found(name="Hammer"), found(name="Saw"), found(name="Drill")]))
    gid = await w.shot()
    await settle(w, 7)
    _, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["Hammer", "Saw", "Drill"]
    assert {d.by for d in drafts} == {"ai"} and drafts[0].box is not None


async def test_invalid_answer_never_becomes_a_draft(make):
    w = await make(Fake([{"items": "not what was asked"}]))
    gid = await w.shot()
    await settle(w, 7)
    group, drafts = await w.drafts(gid)
    assert drafts == [] and group.state == "failed"
    assert group.message == "AI couldn't make sense of this."
    assert await w.db.fetchall("SELECT 1 FROM drafts") == []
    assert w.jobs.gate() is None  # one bad answer closes nothing


@pytest.mark.parametrize(
    ("kind", "words"),
    [("refusal", "declined"), ("truncated", "Too many things")],
)
async def test_answers_that_cannot_be_used_say_why(make, kind, words):
    w = await make(Fake(AiError(kind)))
    gid = await w.shot()
    await settle(w, 7)
    group, _ = await w.drafts(gid)
    assert group.state == "failed" and words in group.message


# -- restarts ------------------------------------------------------------------------------------


async def test_job_resumes_after_kill(tmp_path):
    path = tmp_path / "kill.db"
    child = subprocess.Popen(
        [sys.executable, str(HERE / "kill_jobs_child.py"), str(path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        line = await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 60)
        assert line.strip() == "calling"
    finally:
        child.kill()  # SIGKILL: nothing gets to clean up
        child.wait()
        child.stdout.close()
    w = await World.open(path, Fake(), seed=False)
    try:
        w.clock.now = datetime.now(UTC) + timedelta(minutes=5)
        await w.spending.recover()
        await w.jobs.recover()
        await w.jobs.drain()
        gid = (await w.db.fetchone("SELECT id FROM photo_groups"))["id"]
        assert await w.usage() == ["lost", "settled"]  # the first call was sent, never answered
        assert w.provider.calls == 1
        job = await w.job(gid, "done")
        assert job["attempts"] == 2
        assert [d.name for d in (await w.drafts(gid))[1]] == ["Hammer"]
    finally:
        await w.close()


async def test_photo_that_kills_the_process_stops_after_three(make):
    w = await make()
    gid = await w.shot()
    w.clock.advance(7)
    for taken in (1, 2, 3):
        assert await w.jobs._take(w.clock()) is not None  # taken, then the process dies
        await w.another_jobs(Fake()).recover()
        assert (await w.job(gid))["attempts"] == taken
    assert await w.states(gid) == ["failed"]
    await w.jobs.drain()
    assert w.provider.calls == 0
    assert (await w.drafts(gid))[0].state == "failed"


async def test_clean_stop_costs_no_attempt(make):
    w = await make(Fake(HANG))
    gid = await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    await w.jobs.stop()
    job = await w.job(gid)
    assert job["state"] == "queued" and job["attempts"] == 0
    assert await w.usage() == ["lost"]


# -- delete, undo, move --------------------------------------------------------------------------


async def test_delete_then_undo_reads_nothing_new(make):
    w = await make()
    gid = await w.shot(photos=2)
    await settle(w, 7)
    assert w.provider.calls == 1
    gone = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq"))["id"]
    await w.delete(gone)
    await w.jobs.touch(gid)
    assert (await w.job(gid))["state"] == "queued"
    w.clock.advance(5)
    await w.restore(gone)
    await w.jobs.touch(gid)
    await settle(w, 60)
    assert w.provider.calls == 1
    assert await w.states(gid) == ["done"]
    group, _ = await w.drafts(gid)
    assert group.state == "done" and not group.stale


async def test_deleted_photos_drafts_disappear(make):
    w = await make(Fake([found(name="Hammer", photo=1), found(name="Saw", photo=2)]))
    gid = await w.shot(photos=2)
    await settle(w, 7)
    second = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq DESC"))["id"]
    await w.delete(second)
    assert [d.name for d in (await w.drafts(gid))[1]] == ["Hammer"]
    await w.restore(second)
    assert [d.name for d in (await w.drafts(gid))[1]] == ["Hammer", "Saw"]


async def test_moving_a_group_reads_nothing(make):
    w = await make()
    gid = await w.shot()
    await settle(w, 7)
    await w.db.execute("UPDATE photo_groups SET place_id = 'shed' WHERE id = ?", (gid,))
    await w.jobs.touch(gid)
    await settle(w, 60)
    assert w.provider.calls == 1 and await w.states(gid) == ["done"]


async def test_answer_after_delete_is_dropped(make):
    w = await make()
    w.provider.hold = asyncio.Event()
    gid = await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    await w.delete((await w.db.fetchone("SELECT id FROM photos"))["id"])
    await w.jobs.touch(gid)
    w.provider.hold.set()
    await w.jobs.drain()
    assert await w.db.fetchall("SELECT 1 FROM drafts") == []
    assert await w.states(gid) == ["superseded"] and await w.usage() == ["settled"]


async def test_picture_that_went_missing_waits_for_its_turn_again(make):
    w = await make()
    gid = await w.shot()
    pid = (await w.db.fetchone("SELECT id FROM photos"))["id"]
    w.pictures.missing.add(pid)
    await settle(w, 7)
    row = await w.db.fetchone("SELECT state FROM photos WHERE id = ?", (pid,))
    assert row["state"] == "stored" and w.provider.calls == 0
    w.pictures.missing.clear()
    await w.db.execute("UPDATE photos SET state = 'ready' WHERE id = ?", (pid,))
    await w.jobs.on_photo_ready(pid)
    await settle(w, 13)
    assert w.provider.calls == 1 and (await w.drafts(gid))[0].state == "done"


# -- the service misbehaves ----------------------------------------------------------------------


async def test_outage_of_an_hour_fails_nothing(make):
    w = await make(Fake(AiError("connection"), at_once=1))
    w.provider.clock = w.clock
    gids = [await w.shot() for _ in range(3)]
    await settle(w, 7)
    assert w.jobs.gate().reason == "unreachable"
    assert "Can't reach Anthropic" in w.jobs.gate().message
    for _ in range(3700):
        await settle(w, 1)
    first = w.provider.times[0]
    # one trial each: 30 s, 1, 2, 4, 8 minutes after the last, then every 15 minutes
    assert [(t - first).total_seconds() for t in w.provider.times] == [
        0, 30, 90, 210, 450, 930, 1830, 2730, 3630,
    ]  # fmt: skip
    assert [await w.states(g) for g in gids] == [["queued"]] * 3
    w.provider.plan = [[found()]]
    await settle(w, 900)
    assert w.jobs.gate() is None
    assert [(await w.drafts(g))[0].state for g in gids] == ["done"] * 3


async def test_an_outage_is_given_up_after_two_hours_until_something_happens(make):
    w = await make(Fake(AiError("connection")))
    gid = await w.shot()
    for _ in range(800):
        await settle(w, 10)
    calls = w.provider.calls
    for _ in range(360):
        await settle(w, 10)
    assert w.provider.calls == calls
    assert (await w.drafts(gid))[0].state == "paused"
    w.provider.plan = [[found()]]
    await w.jobs.ask(gid, w.user.id)
    await w.jobs.drain()
    assert (await w.drafts(gid))[0].state == "done"


async def test_retry_after_is_respected(make):
    w = await make(Fake(AiError("rate_limit", retry_after=30), [found()]))
    gid = await w.shot()
    await settle(w, 7)
    assert w.provider.calls == 1 and w.jobs.gate().reason == "busy"
    assert (await w.drafts(gid))[0].state == "paused"
    assert (await w.job(gid))["attempts"] == 0  # given back
    await settle(w, 29)
    assert w.provider.calls == 1
    await settle(w, 5)
    assert w.provider.calls == 2 and w.jobs.gate() is None


async def test_busy_without_a_time_waits_longer_each_time(make):
    w = await make(Fake(AiError("rate_limit")))
    await w.shot()
    await settle(w, 7)
    seen = []
    for _ in range(5):
        before = w.provider.calls
        for _ in range(100):
            await settle(w, 1)
            if w.provider.calls > before:
                break
        seen.append(w.provider.calls - before)
    assert seen == [1] * 5


async def test_bad_key_stops_all_then_new_key_continues(make):
    w = await make(Fake(AiError("auth")))
    gids = [await w.shot() for _ in range(3)]
    await settle(w, 7)
    assert w.jobs.gate().reason == "bad_key" and "no longer accepts" in w.jobs.gate().message
    calls = w.provider.calls
    await settle(w, 3600)
    assert w.provider.calls == calls  # nothing tries again by itself
    w.provider.plan = [[found()]]
    w.cfg.change(anthropic_key="k2")
    w.jobs.wake()
    await w.jobs.drain()
    assert w.jobs.gate() is None
    assert [(await w.drafts(g))[0].state for g in gids] == ["done"] * 3


async def test_try_again_reopens_a_closed_gate(make):
    w = await make(Fake(AiError("unsupported")))
    gid = await w.shot()
    await settle(w, 7)
    assert w.jobs.gate().reason == "unsupported"
    w.provider.plan = [[found()]]
    await w.jobs.ask(gid, w.user.id)
    await w.jobs.drain()
    assert (await w.drafts(gid))[0].state == "done"


async def test_old_keys_error_does_not_stop_the_new_key(make):
    w = await make(Fake(AiError("auth"), [found()]))
    w.provider.hold = asyncio.Event()
    gid = await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    w.cfg.change(anthropic_key="k2")  # a new key while the old one is being refused
    w.provider.hold.set()
    await w.jobs.drain()
    assert w.jobs.gate() is None
    assert (await w.drafts(gid))[0].state == "done"


async def test_credit_is_tried_once_an_hour(make):
    w = await make(Fake(AiError("credit")))
    await w.shot()
    await settle(w, 7)
    assert w.jobs.gate().reason == "no_credit"
    for _ in range(35):
        await settle(w, 60)
    assert w.provider.calls == 1
    for _ in range(30):
        await settle(w, 60)
    assert w.provider.calls == 2


async def test_one_rejected_photo_does_not_stop_the_rest(make):
    w = await make(Fake(AiError("rejected"), [found()]))
    first, second, third = [await w.shot() for _ in range(3)]
    await settle(w, 7)
    assert w.jobs.gate() is None
    shown = sorted([(await w.drafts(g))[0].state for g in (first, second, third)])
    assert shown == ["done", "done", "failed"]


async def test_three_rejected_in_a_row_say_the_model_cannot_read_photos(make):
    w = await make(Fake(AiError("rejected"), at_once=1))
    for _ in range(4):
        await w.shot()
    await settle(w, 7)
    assert w.jobs.gate().reason == "unsupported"
    assert w.provider.calls == 3


async def test_the_limit_pauses_jobs_and_a_new_month_resumes_them(make):
    w = await make(monthly_limit_usd=0)
    gid = await w.shot()
    await settle(w, 7)
    gate = w.jobs.gate()
    assert gate.reason == "limit" and w.provider.calls == 0
    assert "starts again on 1 January" in gate.message
    assert (await w.drafts(gid))[0].state == "paused"
    assert await w.states(gid) == ["queued"]
    w.cfg.change(monthly_limit_usd=50)
    w.jobs.wake()
    await w.jobs.drain()
    assert (await w.drafts(gid))[0].state == "done"


async def test_unexpected_trouble_tries_again_then_fails(make, monkeypatch):
    w = await make()
    gid = await w.shot()

    async def broken(*a, **k):
        raise RuntimeError("our bug")

    monkeypatch.setattr("whatsit.jobs.read", broken)
    await settle(w, 7)
    assert await w.states(gid) == ["queued"] and w.jobs.gate() is None
    await settle(w, 9)
    assert (await w.job(gid))["attempts"] == 0
    await settle(w, 2)
    await settle(w, 59)
    assert await w.states(gid) == ["queued"]
    await settle(w, 2)
    assert await w.states(gid) == ["failed"]


async def test_switched_off_mid_call_keeps_the_answer(make):
    w = await make()
    w.provider.hold = asyncio.Event()
    gid = await w.shot()
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    off, w.provider = w.provider, None  # switched off while it is being read
    assert w.jobs.gate().reason == "ai_off"
    off.hold.set()
    await w.jobs.drain()
    assert (await w.drafts(gid))[1][0].name == "Hammer"
    assert await w.states(gid) == ["done"]


# -- who reads what ------------------------------------------------------------------------------


async def test_backlog_waits_for_a_tap(make):
    w = await make()
    gid = await w.shot(days_old=10)
    assert await w.states(gid) == []
    await settle(w, 600)
    assert w.provider.calls == 0 and (await w.drafts(gid))[0].state == "unread"
    await w.jobs.ask(gid, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == 1 and (await w.drafts(gid))[0].state == "done"


async def test_a_job_that_waited_past_seven_days_waits_for_a_tap(make):
    w = await make(monthly_limit_usd=0)
    gid = await w.shot()
    await settle(w, 7)
    w.cfg.change(monthly_limit_usd=None)
    w.jobs.wake()
    await settle(w, 8 * 86400)
    assert w.provider.calls == 0 and (await w.drafts(gid))[0].state == "unread"


async def test_persons_draft_is_never_replaced(make):
    from whatsit.drafts import add_by_hand
    from whatsit.sessions import find_group

    w = await make(Fake([found(name="Hammer")]))
    mine = await w.shot()
    await add_by_hand(w.db, await find_group(w.db, mine), "My own", 2)
    await w.jobs.touch(mine)
    await settle(w, 60)
    assert w.provider.calls == 0  # a group with a person's draft is never read by itself
    # a job already reading when the person types: its answer is dropped
    other = await w.group()
    await w.photo(other)
    w.provider.hold = asyncio.Event()
    await w.jobs.touch(other)
    w.clock.advance(7)
    await w.jobs.tick()
    await w.provider.until(1)
    await add_by_hand(w.db, await find_group(w.db, other), "By hand", 1)
    w.provider.hold.set()
    await w.jobs.drain()
    assert [d.name for d in (await w.drafts(other))[1]] == ["By hand"]
    # "Read again" adds the AI's, and keeps the person's
    await w.jobs.ask(other, w.user.id)
    await w.jobs.drain()
    assert [(d.name, d.by) for d in (await w.drafts(other))[1]] == [
        ("By hand", "person"),
        ("Hammer", "ai"),
    ]
    await w.jobs.ask(other, w.user.id)
    await w.jobs.drain()
    assert [d.name for d in (await w.drafts(other))[1]] == ["By hand", "Hammer"]


async def test_stale_results_stay_visible(make):
    w = await make(Fake([found(name="One")]))
    gid = await w.shot()
    await settle(w, 7)
    await w.photo(gid)
    await w.jobs.touch(gid)
    group, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["One"] and group.stale and group.state == "waiting"
    w.provider.plan = [[found(name="Two")]]
    await settle(w, 13)
    group, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["Two"] and not group.stale


async def test_nothing_is_read_when_ai_is_off_and_it_starts_when_it_is_set_up(make):
    w = await make()
    off, w.provider = w.provider, None
    gid = await w.shot()
    await settle(w, 7)
    assert w.jobs.gate().reason == "ai_off" and w.jobs.gate().message.startswith("AI isn't set up")
    assert await w.states(gid) == ["queued"]
    w.provider = off
    await w.jobs.drain()
    assert off.calls == 1


async def test_the_sweep_finds_what_was_missed(make):
    w = await make()
    gid = await w.group()
    await w.photo(gid)  # never told to the worker
    await settle(w, 7)
    assert w.provider.calls == 0
    await settle(w, 600)
    await settle(w, 7)
    assert w.provider.calls == 1


async def test_session_id_is_the_one_drafts_are_kept_under(make):
    w = await make()
    gid = await w.shot()
    await settle(w, 7)
    row = await w.db.fetchone("SELECT session_id, value FROM drafts")
    assert row["session_id"] == SESSION and json.loads(row["value"])["name"] == "Hammer"
    assert gid


async def test_a_tap_during_a_busy_spell_is_the_one_trial(make):
    w = await make(Fake(AiError("rate_limit", retry_after=60), [found()], at_once=1))
    a, b = await w.shot(), await w.shot()
    await settle(w, 7)
    assert w.provider.calls == 1 and w.jobs.gate().reason == "busy"
    await w.jobs.ask(a, w.user.id)
    await w.jobs.drain()
    assert (await w.drafts(a))[0].state == "done"  # the tapped group was the trial
    assert w.jobs.gate() is None and w.jobs._busy == 0  # it worked, so the spell is over
    assert (await w.drafts(b))[0].state == "done"


async def test_a_tap_during_the_limit_or_no_credit_does_not_open_the_gate(make):
    w = await make(Fake(AiError("credit"), at_once=1))
    a, _b = await w.shot(), await w.shot()
    await settle(w, 7)
    calls = w.provider.calls
    assert w.jobs.gate().reason == "no_credit"
    await w.jobs.ask(a, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == calls + 1 and w.jobs.gate().reason == "no_credit"
    await w.jobs.drain()
    assert w.provider.calls == calls + 1  # the failed trial is not repeated at once


async def test_an_unrelated_settings_save_does_not_reopen_a_bad_key(make):
    w = await make(Fake(AiError("auth")))
    await w.shot()
    await settle(w, 7)
    calls = w.provider.calls
    w.cfg.change(ollama_url="http://other.example.com")  # not the service in use
    w.jobs.wake()
    await w.jobs.drain()
    assert w.jobs.gate().reason == "bad_key" and w.provider.calls == calls


async def test_rejections_under_old_settings_do_not_close_the_new(make):
    class Changing(Fake):
        async def call(self, *a):
            w.cfg.change(anthropic_key=f"k{self.calls + 2}")  # changed while it is being read
            return await super().call(*a)

    w = await make(Changing(AiError("rejected"), at_once=1))
    for _ in range(3):
        await w.shot()
    await settle(w, 7)
    assert w.provider.calls == 3 and w.jobs.gate() is None


async def test_many_taps_during_a_busy_spell_make_one_trial(make):
    w = await make(Fake(AiError("rate_limit", retry_after=600), at_once=3))
    gids = [await w.shot() for _ in range(5)]
    await settle(w, 7)
    assert w.provider.calls == 3
    w.provider.calls = 0
    for g in gids:
        await w.jobs.ask(g, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == 1
    await settle(w, 300)
    assert w.provider.calls == 1  # Retry-After still holds for the rest
    await settle(w, 400)
    assert w.provider.calls > 1


async def test_many_taps_during_an_outage_make_one_trial_and_keep_the_backoff(make):
    w = await make(Fake(AiError("connection"), at_once=1))
    gids = [await w.shot() for _ in range(5)]
    await settle(w, 7)
    step, until = w.jobs._gate.step, w.jobs._gate.until
    calls = w.provider.calls
    for g in gids:
        await w.jobs.ask(g, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == calls + 1
    assert (w.jobs._gate.step, w.jobs._gate.until) == (step, until)


async def test_read_everything_during_busy_makes_one_call(make):
    w = await make(Fake(AiError("rate_limit", retry_after=600), at_once=1))
    await w.shot()
    await settle(w, 7)  # now busy
    for _ in range(4):
        await w.shot(days_old=10)
    w.provider.calls = 0
    for g in [r["id"] for r in await w.db.fetchall("SELECT id FROM photo_groups")]:
        await w.jobs.ask(g, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == 1
    for g in [r["id"] for r in await w.db.fetchall("SELECT id FROM photo_groups")]:
        await w.jobs.ask(g, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == 1


async def test_read_again_survives_a_delete_and_restore(make):
    w = await make()
    gid = await w.shot(photos=2)
    await settle(w, 7)
    await w.jobs.ask(gid, w.user.id)
    gone = (await w.db.fetchone("SELECT id FROM photos ORDER BY seq"))["id"]
    await w.delete(gone)
    await w.jobs.touch(gid)
    await w.restore(gone)
    await w.jobs.touch(gid)
    live = await w.job(gid, "queued")
    assert live is not None and live["asked"] == 1


@pytest.mark.parametrize("kind", ["connection", "credit"])
async def test_a_tap_then_the_schedule_never_loops_on_a_down_service(make, kind):
    w = await make(Fake(AiError(kind), at_once=1))
    w.provider.clock = w.clock
    gid = await w.shot()
    await settle(w, 7)
    await w.jobs.ask(gid, w.user.id)
    await w.jobs.drain()
    for _ in range(4000):
        await settle(w, 1)
    gaps = [
        (b - a).total_seconds()
        for a, b in zip(w.provider.times, w.provider.times[1:], strict=False)
    ]
    assert 3 <= len(w.provider.times) <= 12
    assert all(g >= 25 for g in gaps[1:])  # gaps[0] is the tap right after the first failure
    assert (await w.states(gid))[-1] == "queued"


async def test_a_tap_in_a_later_outage_window_gets_its_trial(make):
    w = await make(Fake(AiError("connection"), at_once=1))
    a = await w.shot()
    await settle(w, 7)
    await w.jobs.ask(a, w.user.id)
    await w.jobs.drain()
    spent = w.provider.calls
    await w.jobs.ask(a, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == spent  # same window
    await settle(w, 40)  # the scheduled trial fails: a new window
    spent = w.provider.calls
    await w.jobs.ask(a, w.user.id)
    await w.jobs.drain()
    assert w.provider.calls == spent + 1


async def test_a_job_due_while_the_loop_looks_ahead_is_not_slept_through(make):
    """The tick looks just before a job falls due and the look ahead comes just after: the loop must
    try again at once, not sleep the idle minute."""
    w = await make()
    await w.shot()
    w.clock.advance(5.99)
    looked = w.clock()  # what the tick sees: the job is not due yet
    w.clock.advance(0.02)  # by the look ahead it is
    assert await w.jobs._delay(looked) <= 0.1


async def test_an_unreadable_photo_never_leaves_a_group_waiting(make):
    w = await make(Fake())
    lone = await w.group()
    await w.photo(lone, state="unreadable")
    mixed = await w.group()
    await w.photo(mixed)
    await w.photo(mixed, state="unreadable")
    pending = await w.group()
    await w.photo(pending, state="stored")
    view = await w.drafts()
    assert lone not in view.groups  # nothing in it can be read
    assert view.groups[mixed].state == "unread"
    assert view.groups[pending].state == "waiting"  # still being made ready
