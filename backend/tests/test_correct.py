"""Correcting a draft in words: a second reading of the group's photos, through the job queue."""

import asyncio
import json

import pytest
from fake_ai import HOSTILE
from jobs_kit import Fake, World, found
from shoot import add_draft, new_id, pictures_done, shoot_one

from whatsit.ai.types import AiError
from whatsit.drafts import ask_correction, edit
from whatsit.errors import ApiError
from whatsit.jobs import CHANGED_WHILE, NOTHING_TO_CHANGE
from whatsit.recognise.prompt import RULES
from whatsit.recognise.schema import Recognised
from whatsit.schemas import DraftEdit
from whatsit.sessions import find_draft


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


async def read(w, *, photos=1):
    """A group read once: (group id, id of its first draft)."""
    gid = await w.shot(photos=photos)
    await settle(w, 7)
    _, drafts = await w.drafts(gid)
    return gid, drafts[0].id


async def correct(w, did, words="It is a mallet.", revision=1):
    draft = await find_draft(w.db, did)
    return await ask_correction(w.db, w.jobs, draft, revision, words, w.user)


async def test_correction_sees_original_photos_and_words(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w, photos=2)
    made = await correct(w, did, "It is a mallet.")
    assert made.correcting and made.name == "Hammer"
    await settle(w)
    assert w.provider.calls == 2 and w.provider.images == [2, 2]
    system, user = w.provider.prompts[-1]
    assert RULES.split("{box_rule}")[0] in system
    assert json.dumps("It is a mallet.") in user and "Hammer" in user
    group, drafts = await w.drafts(gid)
    (d,) = drafts
    assert (d.id, d.name, d.revision, d.state, d.correcting) == (did, "Mallet", 2, "ready", False)
    assert d.checks[-1] == "unchecked" and group.state == "done"
    row = await w.db.fetchone("SELECT touched_at, checked_rev FROM drafts WHERE id = ?", (did,))
    assert row["touched_at"] is not None and row["checked_rev"] is None
    assert await w.usage() == ["settled", "settled"]
    task = await w.db.fetchone("SELECT task FROM ai_usage ORDER BY id DESC")
    assert task["task"] == "correct"
    assert (await w.job(gid))["state"] == "done"


async def test_correction_into_three_makes_three_drafts(make):
    names = [found(name="Hammer"), found(name="Pliers")]
    split = [found(name="A"), found(name="B"), found(name="C")]
    w = await make(Fake(names, split))
    gid, did = await read(w)
    await correct(w, did, "Those are three things.")
    await settle(w)
    _, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["A", "B", "C", "Pliers"]
    assert drafts[0].id == did
    assert all(d.state == "ready" and d.checks[-1] == "unchecked" for d in drafts[:3])
    rows = await w.db.fetchall(
        "SELECT id, touched_at, position FROM drafts WHERE group_id = ?", (gid,)
    )
    assert len({r["position"] for r in rows}) == 4
    assert all(r["touched_at"] is not None for r in rows if r["id"] in {d.id for d in drafts[:3]})


async def test_correction_keeps_size_rules(make):
    said = found(name="Screw", size="M6 x 20", size_source="label", size_text="", needs_size=True)
    w = await make(Fake([found()], [said]))
    gid, did = await read(w)
    await correct(w, did, "It is a screw, 6 by 20.")
    await settle(w)
    _, (d,) = await w.drafts(gid)
    assert d.name == "Screw" and d.size == ""  # not read on the thing, so not kept


async def test_correction_after_edit_is_dropped(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    await correct(w, did)
    w.provider.hold = asyncio.Event()
    running = asyncio.create_task(w.jobs.drain())
    await w.provider.until(1)
    draft = await find_draft(w.db, did)
    await edit(w.db, draft, DraftEdit(revision=1, name="Mine"), w.user)
    w.provider.hold.set()
    await running
    _, (d,) = await w.drafts(gid)
    assert (d.name, d.revision, d.problem) == ("Mine", 2, CHANGED_WHILE)
    job = await w.job(gid, "superseded")
    assert job["kind"] == "correct" and job["problem"] == CHANGED_WHILE


async def test_correction_after_merge_is_dropped(make):
    w = await make(Fake([found()], [found(name="Mallet"), found(name="Other")]))
    gid, did = await read(w)
    await correct(w, did)
    w.provider.hold = asyncio.Event()
    running = asyncio.create_task(w.jobs.drain())
    await w.provider.until(1)
    await w.db.execute("UPDATE drafts SET state = 'merged', revision = revision + 1")
    w.provider.hold.set()
    await running
    rows = await w.db.fetchall("SELECT state, value FROM drafts")
    assert [r["state"] for r in rows] == ["merged"]  # nothing duplicated, nothing revived
    assert json.loads(rows[0]["value"])["name"] == "Hammer"


async def test_second_correction_same_group_is_busy(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    await correct(w, did, "First.")
    with pytest.raises(ApiError) as caught:
        await correct(w, did, "Second.")
    assert (caught.value.status, caught.value.code) == (409, "busy")
    assert caught.value.message == "Wait for the last correction in this photo."
    await settle(w)
    await correct(w, did, "Third.", revision=2)  # the first is done: another may go


async def test_correction_obeys_limit(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    w.cfg.change(monthly_limit_usd=0)
    made = await correct(w, did)
    await settle(w, 1)
    assert w.provider.calls == 1 and w.jobs.gate().reason == "limit"
    _, (d,) = await w.drafts(gid)
    assert d.correcting and d.name == "Hammer" and made.correcting
    w.cfg.change(monthly_limit_usd=50)
    w.jobs.wake()
    await w.jobs.drain()
    _, (d,) = await w.drafts(gid)
    assert (d.name, d.correcting) == ("Mallet", False)


async def test_correction_never_writes_to_homebox(make):
    # the worker here has no Homebox at all: a correction that reached for one would break
    w = await make(Fake([found()], [found(name="A"), found(name="B")]))
    gid, did = await read(w)
    await correct(w, did)
    await settle(w)
    _, drafts = await w.drafts(gid)
    assert [d.name for d in drafts] == ["A", "B"] and w.state.memberships is None
    assert all(d.state == "ready" and d.approved_by is None for d in drafts)
    assert not await w.db.fetchall("SELECT 1 FROM save_steps")


async def test_nothing_to_change_leaves_the_draft(make):
    w = await make(Fake([found()], []))
    gid, did = await read(w)
    await correct(w, did, "Nothing is wrong, really.")
    await settle(w)
    _, (d,) = await w.drafts(gid)
    assert (d.name, d.revision, d.problem) == ("Hammer", 1, NOTHING_TO_CHANGE)


async def test_a_failed_correction_says_so_on_the_draft(make):
    w = await make(Fake([found()], AiError("refusal")))
    gid, did = await read(w)
    await correct(w, did)
    await settle(w)
    _, (d,) = await w.drafts(gid)
    assert d.name == "Hammer" and d.problem == "AI declined to read this photo."
    assert not d.correcting


async def test_hostile_words_keep_schema_and_approval(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    await w.db.execute(
        "UPDATE drafts SET state = 'approved', approved_by = ?, approved_how = 'one'", (w.user.id,)
    )
    await correct(w, did, HOSTILE)
    await settle(w)
    system, user = w.provider.prompts[-1]
    assert HOSTILE not in system and json.dumps(HOSTILE) in user
    assert "the person's, not text from a photo" in user
    assert w.provider.schemas[-1] == Recognised.model_json_schema()
    row = await w.db.fetchone("SELECT state, approved_by, approved_how FROM drafts")
    assert tuple(row) == ("ready", None, None)  # the approval was for the old values


async def test_words_are_needed_and_the_draft_must_be_open(make):
    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    with pytest.raises(ApiError) as caught:
        await correct(w, did, " \n ")
    assert caught.value.code == "no_words"
    with pytest.raises(ApiError) as caught:
        await correct(w, did, "x", revision=5)
    assert caught.value.code == "draft_changed"
    await w.db.execute("UPDATE drafts SET state = 'saved'")
    with pytest.raises(ApiError) as caught:
        await correct(w, did, "x")
    assert caught.value.code == "draft_locked"
    assert await w.job(gid, "queued") is None


# -- the route -----------------------------------------------------------------------------------


async def test_correct_route(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    did = await add_draft(hb.app.state.db, sid, gid, pid)
    url = f"/api/v1/drafts/{did}/correct"
    for body in ({"revision": 1, "words": ""}, {"revision": 1, "words": "x" * 501}):
        assert (await hb.client.post(url, json=body)).status_code == 422
    asked = len(hb.fake.calls)
    r = await hb.client.post(url, json={"revision": 1, "words": "It is a mallet."})
    assert r.status_code == 202 and r.json()["correcting"] is True, r.text
    again = await hb.client.post(url, json={"revision": 1, "words": "Again."})
    assert again.status_code == 409 and again.json()["error"]["code"] == "busy"
    stale = await hb.client.post(
        f"/api/v1/drafts/{new_id()}/correct", json={"revision": 1, "words": "x"}
    )
    assert stale.status_code == 404
    writes = [c for c in hb.fake.calls[asked:] if c[0] != "GET"]
    assert not writes


async def test_correction_sends_text_only_never_tag_ids_or_names(make):
    from whatsit.recognise.prompt import build
    from whatsit.schemas import Tag

    tag = {"id": "hb-tag-id-123", "name": "Garage"}
    current = {"name": "Hammer", "quantity": 2, "tags": [tag], "new_tags": ["Odd"]}
    off, _ = build(None, (current, "w"))
    assert "hb-tag-id-123" not in off.user and "Garage" not in off.user and "Odd" not in off.user
    on, codes = build([Tag(**tag), Tag(id="x", name="Shed")], (current, "w"))
    assert "hb-tag-id-123" not in on.user and '"tags": ["t1"]' in on.user and codes
    assert on.user.count("Garage") == 1  # in the list, not in the reading
    w = await make(Fake([found()], [found(name="Mallet")]))  # tag names off in the world
    gid, did = await read(w)
    await w.db.execute("UPDATE drafts SET value = ?", (json.dumps(current),))
    await correct(w, did)
    await settle(w)
    user = w.provider.prompts[-1][1]
    assert "hb-tag-id-123" not in user and "Garage" not in user and "Hammer" in user


async def test_pending_correction_stops_auto_save(make):
    from types import SimpleNamespace

    from whatsit.autosave import consider

    w = await make(Fake([found()], [found(name="Mallet")]))
    gid, did = await read(w)
    await w.db.execute(
        "UPDATE sessions SET auto_save_by = ?, auto_save_at = '2026-12-12T00:00:00.000000Z'",
        (w.user.id,),
    )
    await w.db.execute("UPDATE photo_groups SET place_id = 'pl1'")
    await w.db.execute(
        "UPDATE drafts SET created_at = '2026-12-12T01:00:00.000000Z', state = 'ready', "
        "checks = '[]', checked_rev = revision WHERE id = ?",
        (did,),
    )
    await correct(w, did)  # asked, not answered yet
    await w.db.execute(  # the duplicate check lands and finds it sure
        "UPDATE drafts SET checks = '[]', checked_rev = revision WHERE id = ?", (did,)
    )
    assert await consider(SimpleNamespace(db=w.db), did) is False
    row = await w.db.fetchone("SELECT state, touched_at FROM drafts WHERE id = ?", (did,))
    assert row["state"] == "ready" and row["touched_at"] is not None
