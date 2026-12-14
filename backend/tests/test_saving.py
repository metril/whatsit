"""Saving drafts to Homebox: every step recorded, nothing ever made twice."""

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
import respx
from fake_homebox import new_id
from save_kit import KEYS, SESSION, Killed, noisy, open_world

import whatsit
from whatsit import drafts
from whatsit.errors import ApiError
from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxNotFound,
    HomeboxUnauthorized,
    HomeboxUnavailable,
)
from whatsit.saving import (
    AT_ONCE,
    BUG,
    GAVE_UP,
    ITEM_GONE,
    NO_ACCESS,
    NO_SERVER,
    PHOTO_GONE,
    PHOTO_NOT_KEPT,
    PHOTO_WAIT_S,
    RECONNECT,
    REFUSED,
    STILL_PREPARING,
    TOO_BIG,
    TROUBLE,
    Saver,
    item_name,
)
from whatsit.sessions import find_draft

HERE = Path(__file__).parent
SRC = Path(whatsit.__file__).parent
BOX = [0.1, 0.1, 0.5, 0.5]


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        yield w
        await w.close()


async def save(w, saver=None):
    saver = saver or w.saver()
    claimed = await saver.save_session(SESSION)
    await saver.drain()
    return claimed


def kill_at(monkeypatch, w, method, phase, *, nth=1):
    """Die at the `nth` call of a Homebox write: before it is sent, after Homebox kept it but
    before the answer came, or after the answer came (before anything is recorded)."""
    real = getattr(HomeboxClient, method)
    seen = [0]

    async def dying(self, *a, **kw):
        seen[0] += 1
        if seen[0] != nth:
            return await real(self, *a, **kw)
        if phase == "before":
            raise Killed
        if phase == "wrote":
            w.fake.lose_answer = True
            try:
                await real(self, *a, **kw)
            except HomeboxUnavailable:
                raise Killed from None
            finally:
                w.fake.lose_answer = False
        result = await real(self, *a, **kw)
        raise Killed(result)

    monkeypatch.setattr(HomeboxClient, method, dying)
    return lambda: monkeypatch.setattr(HomeboxClient, method, real)


async def dies(w):
    with pytest.raises(Killed):
        await save(w)


def names(w):
    return sorted(u["name"] for u in w.fake.uploads)


# -- a kill at any moment ------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["before", "wrote", "answered"])
@pytest.mark.parametrize(
    ("step", "method", "nth"),
    [("create", "create_item", 1), ("update", "update_item", 1),
     ("crop", "attach_photo", 1), ("photo", "attach_photo", 2)],
)  # fmt: skip
async def test_kill_at_every_save_step_creates_one_item(
    world, monkeypatch, step, method, nth, phase
):
    w = world
    (did,) = await w.seed(box=BOX)
    undo = kill_at(monkeypatch, w, method, phase, nth=nth)
    await dies(w)
    assert (await w.draft(did))["state"] == "saving"  # it died: nothing finished it
    undo()
    w.clock.advance(31)
    again = w.saver()  # the process starts again on the same files
    await again.drain()
    (item,) = w.items()
    assert (await w.draft(did))["state"] == "saved"
    assert (await w.draft(did))["homebox_id"] == item["id"]
    assert len(w.fake.posts) == 1
    assert sorted(a["title"] for a in item["attachments"]) == ["p1-0-crop.jpg", "p1-0.jpg"]
    assert "whatsit:" not in item["description"] and item["description"] == "Steel head."
    assert len(w.fake.uploads) == 2  # the crop and the whole photo, once each
    assert [a["primary"] for a in item["attachments"] if a["title"].endswith("-crop.jpg")] == [True]


async def test_kill_before_the_last_record(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def dying(self, *a):
        raise Killed

    real = Saver._finish
    monkeypatch.setattr(Saver, "_finish", dying)
    await dies(w)
    assert (await w.draft(did))["state"] == "saving"
    monkeypatch.setattr(Saver, "_finish", real)
    await w.saver().drain()
    assert (await w.draft(did))["state"] == "saved" and len(w.items()) == 1
    assert len(w.fake.posts) == 1


# -- not making it twice -------------------------------------------------------------------------


async def test_lost_create_response_adopts_item(world):
    w = world
    (did,) = await w.seed()
    w.fake.lose_answer = True
    saver = w.saver()
    await save(w, saver)
    w.fake.lose_answer = False
    assert (await w.draft(did))["state"] == "saving"
    assert (await w.draft(did))["problem"] == TROUBLE
    w.clock.advance(6)  # a retry in the first seconds still waits: the first try may be on its way
    await saver.drain()
    assert len(w.fake.posts) == 1 and (await w.steps(did))["create"] == "started"
    w.clock.advance(31)
    await saver.drain()
    assert len(w.fake.posts) == 1 and len(w.items()) == 1
    assert (await w.draft(did))["state"] == "saved"


async def test_adopts_archived_item(world):
    w = world
    (did,) = await w.seed()
    w.fake.lose_answer = True
    saver = w.saver()
    await save(w, saver)
    w.fake.lose_answer = False
    (made,) = w.items()
    made["archived"] = True
    w.clock.advance(40)
    await saver.drain()
    assert len(w.fake.posts) == 1 and len(w.items()) == 1
    assert (await w.draft(did))["state"] == "saved"


async def test_item_never_found_is_made_again_with_the_same_marker(world):
    w = world
    (did,) = await w.seed()
    w.fake.drop_create = True  # the create is lost before Homebox made anything
    saver = w.saver()
    await save(w, saver)
    w.fake.drop_create = False
    w.clock.advance(40)
    await saver.drain()
    assert len(w.items()) == 1 and len(w.fake.posts) == 2
    first, second = w.fake.posts
    assert first["description"] == second["description"] and "whatsit:" in first["description"]
    assert (await w.draft(did))["state"] == "saved"


async def test_two_approvers_one_item(world):
    w = world
    await w.seed()
    first, second = w.saver(), w.saver()
    claimed = await asyncio.gather(first.save_session(SESSION), second.save_session(SESSION))
    assert sorted(claimed) == [0, 1]
    await asyncio.gather(first.drain(), second.drain())
    w.clock.advance(31)
    await asyncio.gather(first.drain(), second.drain())
    assert len(w.items()) == 1 and len(w.fake.posts) == 1
    assert len(w.fake.uploads) == 1


async def test_save_resumes_after_sigkill(tmp_path):
    child = subprocess.Popen(
        [sys.executable, str(HERE / "kill_save_child.py"), str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        line = await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 60)
        assert line.strip() == "wrote"
    finally:
        child.kill()  # SIGKILL: Homebox has the item, nothing here knows
        child.wait()
        child.stdout.close()
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path, state_file=tmp_path / "homebox.json", load=True)
        try:
            assert len(w.items()) == 1
            w.clock.advance(31)
            await w.saver().drain()
            (item,) = w.items()
            assert (await w.draft("d1"))["state"] == "saved"
            assert len(w.fake.posts) == 0  # this process made nothing: it found the item
            assert sorted(a["title"] for a in item["attachments"]) == ["p1-0-crop.jpg", "p1-0.jpg"]
            assert item["description"] == "Steel head."
        finally:
            await w.close()


# -- what is sent --------------------------------------------------------------------------------


async def test_put_keeps_location_and_sends_everything(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    kill_at(monkeypatch, w, "update_item", "before")
    await dies(w)
    (item,) = w.items()
    item["locationId"] = w.place["id"]  # an item inside an item has its own location
    item.update({"assetId": "000-007", "soldDate": "2026-02-03", "fields": [{"name": "k"}],
                 "archived": False, "syncChildEntityLocations": True})  # fmt: skip
    monkeypatch.undo()
    w.clock.advance(31)
    await w.saver().drain()
    (put,) = w.fake.puts
    assert put["parentId"] == w.place["id"] and put["locationId"] == w.place["id"]
    for key in ("assetId", "soldDate", "fields", "syncChildEntityLocations", "archived", "name"):
        assert put[key] == item[key] or key == "name"
    assert put["name"] == "Hammer" and put["serialNumber"] == "SN-7" and put["notes"] == "Loose"
    assert put["quantity"] == 2 and put["manufacturer"] == "Acme" and put["modelNumber"] == "H-1"
    assert "attachments" not in put and "tags" not in put and "tagIds" in put
    assert (await w.draft(did))["state"] == "saved"


def test_name_carries_the_size_within_255():
    assert item_name("Hex bolt", "M6 x 20 mm") == "Hex bolt, M6 x 20 mm"
    assert item_name("Hex bolt", "") == "Hex bolt"
    long = "x" * 300
    assert item_name(long, "") == "x" * 255
    out = item_name(long, "M6 x 20 mm")
    assert len(out) == 255 and out.endswith(", M6 x 20 mm") and out.startswith("xxx")


async def test_size_and_long_texts_reach_homebox_within_limits(world):
    w = world
    await w.seed(name="N" * 255, size="M6 x 20 mm", description="d" * 1500)
    await save(w)
    (item,) = w.items()
    assert len(item["name"]) == 255 and item["name"].endswith(", M6 x 20 mm")
    assert len(w.fake.posts[0]["description"]) <= 1000
    assert (
        w.fake.posts[0]["description"].endswith(w.fake.posts[0]["description"].split("\n\n")[-1])
        and "\n\nwhatsit:" in w.fake.posts[0]["description"]
    )
    assert item["description"] == "d" * 1000


async def test_marker_never_left_in_description(world):
    w = world
    await w.seed(drafts=3, description="")
    await save(w)
    assert len(w.items()) == 3
    for item in w.items():
        assert "whatsit:" not in item["description"]
    for body in w.fake.posts:
        assert body["description"].startswith("\n\nwhatsit:")


async def test_deleted_tag_is_left_out(world):
    w = world
    kept, gone = new_id(), new_id()
    w.fake.tags[w.cid] = [{"id": kept, "name": "Tools"}]
    tags = [{"id": kept, "name": "Tools"}, {"id": gone, "name": "Old"}]
    await w.seed(tags=tags)
    await save(w)
    assert w.fake.posts[0]["tagIds"] == [kept]


async def test_first_photo_is_main_for_a_draft_made_by_hand(world):
    w = world
    (did,) = await w.seed(photos=3)
    await w.db.execute("UPDATE drafts SET photo_id = NULL WHERE id = ?", (did,))
    await save(w)
    assert [u["primary"] for u in w.fake.uploads] == ["true", "false", "false"]
    assert names(w) == ["p1-0.jpg", "p1-1.jpg", "p1-2.jpg"]


async def test_at_most_ten_photos_and_the_drafts_own_among_them(world):
    w = world
    (did,) = await w.seed(photos=12)
    await w.db.execute("UPDATE drafts SET photo_id = 'p1-11' WHERE id = ?", (did,))
    await save(w)
    sent = names(w)
    assert len(sent) == 10 and "p1-11.jpg" in sent and "p1-10.jpg" not in sent


async def test_place_is_read_at_each_step(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    kill_at(monkeypatch, w, "update_item", "before")
    await dies(w)  # the item is made at the old place
    other = w.fake.place("Cellar")
    w.fake.trees[w.cid].append(other)
    await w.db.execute("UPDATE photo_groups SET place_id = ?", (other["id"],))
    monkeypatch.undo()
    w.clock.advance(31)
    await w.saver().drain()
    (item,) = w.items()
    assert item["parent"]["id"] == other["id"] and "locationId" not in item
    assert len(w.fake.posts) == 1 and (await w.draft(did))["state"] == "saved"


# -- photos --------------------------------------------------------------------------------------


async def test_retry_skips_photos_already_there(world):
    w = world
    (did,) = await w.seed(box=BOX)
    saver = w.saver()
    await save(w, saver)
    assert len(w.fake.uploads) == 2
    await w.db.execute("DELETE FROM save_steps WHERE step LIKE 'photo:%' OR step = 'done'")
    await w.db.execute("UPDATE drafts SET state = 'saving' WHERE id = ?", (did,))
    await saver.drain()
    assert len(w.fake.uploads) == 2 and (await w.draft(did))["state"] == "saved"


async def test_photo_answered_but_not_kept_is_sent_again(world):
    w = world
    (did,) = await w.seed(box=BOX)
    w.fake.drop_next_attachment = True
    await save(w)
    assert (await w.draft(did))["state"] == "saving"  # not "saved" with a photo missing
    w.clock.advance(6)
    await w.saver().drain()
    assert (await w.draft(did))["state"] == "saved"
    assert len(w.fake.uploads) == 3  # the dropped one was sent again, the kept one was not
    (item,) = w.items()
    assert sorted(a["title"] for a in item["attachments"]) == ["p1-0-crop.jpg", "p1-0.jpg"]


async def test_photo_never_kept_fails_visibly(world):
    w = world
    (did,) = await w.seed(box=BOX)
    w.fake.drop_all_attachments = True
    saver = w.saver()
    await save(w, saver)
    for _ in range(4):
        w.clock.advance(6)
        await saver.drain()
    row = await w.draft(did)
    assert row["state"] == "save_failed"
    assert row["problem"] == PHOTO_NOT_KEPT.format(n=2)
    assert row["saved_at"] is None
    assert len(w.fake.uploads) == 6  # 2 photos, each sent 3 times


async def test_photo_not_kept_then_retry_saves(world):
    w = world
    (did,) = await w.seed(box=BOX)
    w.fake.drop_all_attachments = True
    saver = w.saver()
    await save(w, saver)
    for _ in range(4):
        w.clock.advance(6)
        await saver.drain()
    assert (await w.draft(did))["state"] == "save_failed"
    w.fake.drop_all_attachments = False
    before = len(w.fake.uploads)
    await save(w, saver)
    assert (await w.draft(did))["state"] == "saved"
    (item,) = w.items()
    assert sorted(a["title"] for a in item["attachments"]) == ["p1-0-crop.jpg", "p1-0.jpg"]
    assert len(w.fake.uploads) == before + 2


async def test_skipped_crop_not_rechecked(world):
    w = world
    (did,) = await w.seed(box=[0.1, 0.1, 0.001, 0.001])  # a crop too small to send
    await save(w)
    assert (await w.draft(did))["state"] == "saved"
    assert len(w.fake.uploads) == 1
    steps = await w.db.fetchall("SELECT step, outcome FROM save_steps WHERE step LIKE 'photo:%'")
    assert {r["step"]: r["outcome"] for r in steps}[
        f"photo:{(await w.draft(did))['photo_id']}:crop"
    ] == "skipped"
    assert not await w.db.fetchall("SELECT 1 FROM save_steps WHERE step = 'photo-check'")


async def test_500_after_attach_is_not_a_second_photo(world, monkeypatch):
    w = world
    (did,) = await w.seed(box=BOX)
    real = HomeboxClient.attach_photo
    calls = [0]

    async def flaky(self, *a, **kw):
        calls[0] += 1
        w.fake.fail_after_write = calls[0] == 1  # Homebox keeps the first and answers 503
        return await real(self, *a, **kw)

    monkeypatch.setattr(HomeboxClient, "attach_photo", flaky)
    saver = w.saver()
    await save(w, saver)
    assert (await w.draft(did))["state"] == "saving"
    w.clock.advance(6)
    await saver.drain()
    assert names(w) == ["p1-0-crop.jpg", "p1-0.jpg"]
    assert (await w.draft(did))["state"] == "saved"


async def test_413_shrinks_and_retries(world):
    w = world
    big = noisy(900)
    w.pictures.default = big
    (did,) = await w.seed()
    w.fake.upload_limit = int(len(big) * 0.6)
    await save(w)
    (item,) = w.items()
    assert (await w.draft(did))["state"] == "saved"
    assert len(item["attachments"]) == 1 and len(w.fake.uploads) == 1
    assert len(w.fake.uploads[0]["raw"]) <= w.fake.upload_limit


async def test_413_gives_up_clearly(world):
    w = world
    w.pictures.default = noisy(900)
    (did,) = await w.seed()
    w.fake.upload_limit = 50
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == TOO_BIG
    assert w.fake.uploads == []


# -- trouble -------------------------------------------------------------------------------------


async def test_outage_mid_shelf_resumes_without_duplicates(world):
    w = world
    dids = await w.seed(drafts=6, box=BOX)

    async def go_down():
        if len(w.fake.posts) >= 2:
            w.fake.down = True

    w.fake.after_write = go_down
    saver = w.saver()
    await save(w, saver)
    mid = [(await w.draft(d))["state"] for d in dids]
    assert "saving" in mid
    for d in dids:
        row = await w.draft(d)
        assert row["state"] in ("saving", "saved")
        if row["state"] == "saving":
            assert row["problem"] in (TROUBLE, None)
    w.fake.down = False
    w.fake.after_write = None
    for _ in range(8):  # the retries come after 5, 10, 20 ... seconds
        w.clock.advance(400)
        await saver.drain()
    assert [(await w.draft(d))["state"] for d in dids] == ["saved"] * 6
    assert len(w.items()) == 6 and len(w.fake.posts) == 6
    assert len(w.fake.uploads) == 12
    for item in w.items():
        assert len(item["attachments"]) == 2


async def test_an_hour_of_outage_fails_the_draft(world):
    w = world
    (did,) = await w.seed()
    w.fake.down = True
    saver = w.saver()
    await save(w, saver)
    row = await w.draft(did)
    assert row["state"] == "saving" and row["problem"] == TROUBLE
    for _ in range(7):  # every retry fails
        w.clock.advance(301)
        await saver.drain()
        assert (await w.draft(did))["state"] == "saving"
    w.clock.advance(3600)
    await saver.drain()
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == GAVE_UP


async def test_retry_waits_grow(world):
    w = world
    await w.seed()
    w.fake.down = True
    saver = w.saver()
    await save(w, saver)
    asked = len(w.fake.calls)
    w.clock.advance(4)
    await saver.drain()
    assert len(w.fake.calls) == asked  # not yet: 5 s
    w.clock.advance(1.5)
    await saver.drain()
    assert len(w.fake.calls) > asked
    asked = len(w.fake.calls)
    w.clock.advance(9)
    await saver.drain()
    assert len(w.fake.calls) == asked  # the second wait is 10 s
    w.clock.advance(1.5)
    await saver.drain()
    assert len(w.fake.calls) > asked


async def test_expired_key_waits_then_resumes(world):
    w = world
    (did,) = await w.seed()
    w.fake.keys.pop(KEYS["Alex"])  # Homebox turns the key down
    saver = w.saver()
    await save(w, saver)
    row = await w.draft(did)
    assert row["state"] == "saving" and row["problem"] == RECONNECT.format(name="Alex")
    w.clock.advance(10_000)
    asked = len(w.fake.calls)
    await saver.drain()
    assert len(w.fake.calls) == asked  # it waits for a new key, it does not keep asking
    w.fake.keys[KEYS["Alex"]] = w.fake.keys[KEYS["Bea"]]
    saver.wake()
    await saver.drain()
    assert (await w.draft(did))["state"] == "saved"


async def test_a_key_turned_down_before_asking_waits_too(world):
    w = world
    (did,) = await w.seed()
    w.state.memberships.rejected.add(w.people["Alex"])
    saver = w.saver()
    await save(w, saver)
    assert (await w.draft(did))["problem"] == RECONNECT.format(name="Alex")
    assert w.fake.calls == []
    w.state.memberships.rejected.clear()
    saver.wake()
    await saver.drain()
    assert (await w.draft(did))["state"] == "saved"


async def test_forbidden_fails_and_reopen_lets_another_approve(world):
    w = world
    (did,) = await w.seed()

    async def lose_access():
        w.fake.keys[KEYS["Alex"]] = []

    w.fake.after_write = lose_access  # after the item is made
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed"
    assert row["problem"] == NO_ACCESS.format(name="Alex")
    (made,) = w.items()
    w.fake.after_write = None
    draft = await find_draft(w.db, did)
    ready = await drafts.reopen(w.db, draft, draft.revision)
    assert ready.state == "ready"
    assert (await w.steps(did))["create"] == "done"  # the steps are kept
    bea = type("U", (), {"id": w.people["Bea"], "name": "Bea"})()
    draft = await find_draft(w.db, did)
    await drafts.approve(w.db, w.state.memberships, draft, draft.revision, bea)
    await save(w)
    assert (await w.draft(did))["state"] == "saved"
    assert [i["id"] for i in w.items()] == [made["id"]] and len(w.fake.posts) == 1
    assert (await w.draft(did))["homebox_id"] == made["id"]


async def test_deleted_place_fails_clearly(world):
    w = world
    (did,) = await w.seed()
    w.fake.trees[w.cid][0]["children"].clear()
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed"
    assert row["problem"] == (
        "The place Shed / Top isn't in Homebox any more. Move the photo to another place."
    )
    assert w.fake.posts == [] and w.items() == []


async def test_a_place_cleared_midway_fails(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    await w.db.execute("UPDATE photo_groups SET place_id = NULL")
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == "Choose a place for this item first."
    assert w.fake.posts == []


async def test_removed_photo_stops_its_draft(world):
    w = world
    (did,) = await w.seed()

    async def remove():
        await w.db.execute("UPDATE photos SET deleted_at = ?", ("2026-12-12T11:00:00Z",))

    w.fake.after_write = remove  # after the item is made
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == PHOTO_GONE
    assert w.fake.uploads == []
    # a draft whose photo is gone is not claimed at all
    await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    assert await w.saver().save_session(SESSION) == 0


async def test_purged_photo_fails_its_draft_but_other_purged_photos_are_skipped(world):
    w = world
    (did,) = await w.seed(photos=2)
    w.pictures.gone.add("p1-1")  # another photo of the group: skipped
    await save(w)
    assert (await w.draft(did))["state"] == "saved" and names(w) == ["p1-0.jpg"]
    (other,) = await w.seed()
    w.pictures.gone.add("p2-0")  # the draft's own photo
    await save(w)
    assert (await w.draft(other))["problem"] == PHOTO_GONE


async def test_homebox_refusal_fails_the_draft(world):
    w = world
    (did,) = await w.seed()
    import httpx

    w.fake.override = lambda r: (
        (httpx.Response(422, json={"error": "no"}) if r.method == "POST" else None)
        or w.fake._answer(r)
    )
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == REFUSED


async def test_item_deleted_in_homebox_starts_over_on_retry(world):
    w = world
    (did,) = await w.seed()
    killed = []

    async def delete_item():
        if not killed:
            killed.append(1)
            w.fake.items[w.cid].clear()

    w.fake.after_write = delete_item
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == ITEM_GONE
    assert await w.steps(did) == {}
    assert await w.saver().save_session(SESSION) == 1
    await w.saver().drain()
    assert (await w.draft(did))["state"] == "saved" and len(w.items()) == 1


async def test_our_own_bug_retries_twice_then_fails(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def broken(self, *a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(HomeboxClient, "tags", broken)
    saver = w.saver()
    await save(w, saver)
    assert (await w.draft(did))["state"] == "saving"
    w.clock.advance(11)
    await saver.drain()
    assert (await w.draft(did))["state"] == "saving"
    w.clock.advance(61)
    await saver.drain()
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == BUG
    assert w.fake.posts == []


async def test_only_three_at_once(world, monkeypatch):
    w = world
    await w.seed(drafts=8)
    live = peak = 0
    real = HomeboxClient.create_item

    async def counted(self, item):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.02)
        try:
            return await real(self, item)
        finally:
            live -= 1

    monkeypatch.setattr(HomeboxClient, "create_item", counted)
    await save(w)
    assert peak == AT_ONCE and len(w.items()) == 8


async def test_only_approved_drafts_are_claimed(world):
    w = world
    dids = await w.seed(drafts=4)
    await w.db.execute(
        "UPDATE drafts SET state = 'ready', approved_by = NULL WHERE id = ?", (dids[0],)
    )
    await w.db.execute("UPDATE drafts SET state = 'skipped' WHERE id = ?", (dids[1],))
    await w.db.execute(
        "UPDATE drafts SET state = 'approved', approved_by = NULL WHERE id = ?", (dids[2],)
    )
    assert await save(w) == 1
    assert len(w.items()) == 1 and (await w.draft(dids[3]))["state"] == "saved"
    for d in dids[:3]:
        assert (await w.draft(d))["homebox_id"] is None


# -- the rules about where writes may come from --------------------------------------------------

WRITES = {"create_item", "update_item", "create_tag", "attach_photo", "attach_link"}
SAVING = {"create_item", "update_item", "create_tag", "attach_photo"}


def test_only_saving_writes_to_homebox():
    called = {}
    for file in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in WRITES
            ):
                called.setdefault(file.relative_to(SRC).as_posix(), set()).add(node.func.attr)
    assert called == {
        "saving.py": SAVING,
        "documents/save.py": {"update_item", "attach_link"},
        "tidy/save.py": {"update_item", "create_tag"},
    }


FORBIDDEN = (
    "whatsit.ai",
    "whatsit.jobs",
    "whatsit.spending",
    "whatsit.recognise",
    "whatsit.drafts",
    "whatsit.labels",
    "whatsit.routes_labels",
    "whatsit.documents",
    "whatsit.routes_documents",
    "whatsit.routes_ai",
)


def _imports(module: str, seen: set[str]) -> None:
    if module in seen or not module.startswith("whatsit"):
        return
    seen.add(module)
    path = SRC.joinpath(*module.split(".")[1:])
    file = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    if not file.exists():
        return
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        else:
            continue
        for name in names:
            _imports(name, seen)


def test_saves_never_read_ai_state():
    seen: set[str] = set()
    _imports("whatsit.saving", seen)
    assert "whatsit.crops" in seen
    bad = sorted(m for m in seen if m.startswith(FORBIDDEN))
    assert not bad, f"saving reaches {bad}"


def test_tidy_saves_never_read_ai_state():
    """Saving what a person ticked never reaches the AI, its spending, or the modules that ask it
    (it reads only the stored suggestion). Every module it reaches is checked, transitively.
    Only `whatsit.documents.shortlist` and `whatsit.documents.schema` are allowed from the
    documents package: plain text rules and types that ask nothing."""
    seen: set[str] = set()
    _imports("whatsit.tidy.save", seen)
    assert "whatsit.tidy.view" in seen
    allowed = ("whatsit.documents.shortlist", "whatsit.documents.schema")
    forbidden = (*FORBIDDEN, *TIDY_ASKS_AI)
    bad = sorted(m for m in seen if m.startswith(forbidden) and not m.startswith(allowed))
    assert not bad, f"tidy saves reach {bad}"


TIDY_ASKS_AI = ("whatsit.tidy.suggest", "whatsit.tidy.prompt", "whatsit.tidy.pick")


SAVE_FORBIDDEN = (
    "whatsit.ai",
    "whatsit.jobs",
    "whatsit.spending",
    "whatsit.recognise",
    "whatsit.drafts",
    "whatsit.labels",
    "whatsit.routes_labels",
    "whatsit.routes_ai",
    "whatsit.routes_documents",
    "whatsit.documents.check",
    "whatsit.documents.match",
    "whatsit.documents.prompt",
)


def test_document_saves_never_read_ai_state():
    seen: set[str] = set()
    _imports("whatsit.documents.save", seen)
    assert "whatsit.documents.proposals" in seen
    bad = sorted(m for m in seen if m.startswith(SAVE_FORBIDDEN))
    assert not bad, f"document saves reach {bad}"


# -- through the app -----------------------------------------------------------------------------


async def test_save_button_saves_an_approved_draft_in_the_app(hb):
    from shoot import add_draft, pictures_done, shoot_one

    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    shed = hb.fake.place("Shed")
    hb.fake.trees[hb.collection].append(shed)
    r = await hb.client.patch(
        f"/api/v1/sessions/{sid}/groups/{gid}",
        json={"place_id": shed["id"], "place_path": ["Shed"]},
    )
    assert r.status_code == 200
    did = await add_draft(hb.app.state.db, sid, gid, pid, size="M6")
    r = await hb.client.post(f"/api/v1/sessions/{sid}/save")
    assert r.status_code == 202 and r.json() == {"queued": 0}  # nothing is approved yet
    r = await hb.client.post(f"/api/v1/drafts/{did}/approve", json={"revision": 1})
    assert r.status_code == 200 and r.json()["state"] == "approved"
    assert hb.fake.posts == []  # approving writes nothing
    r = await hb.client.post(f"/api/v1/sessions/{sid}/save")
    assert r.status_code == 202 and r.json() == {"queued": 1}
    async with asyncio.timeout(20):
        while (await hb.app.state.db.fetchone("SELECT state FROM drafts"))["state"] != "saved":
            await asyncio.sleep(0.05)
    (item,) = hb.fake.items[hb.collection].values()
    assert item["name"] == "Hammer, M6" and item["parent"]["id"] == shed["id"]
    assert len(hb.fake.posts) == 1 and len(hb.fake.uploads) == 1
    assert hb.fake.uploads[0]["primary"] == "true"
    row = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"][0]
    assert row["state"] == "saved"


async def test_connecting_a_key_wakes_the_saver(hb, monkeypatch):
    woken = []
    monkeypatch.setattr(hb.app.state.saver, "wake", lambda: woken.append(1))
    r = await hb.client.put("/api/v1/me/connections/homebox", json={"token": hb.key})
    assert r.json()["ok"] is True and woken == [1]


async def test_changing_settings_wakes_the_saver(hb, monkeypatch):
    from conftest import login_as, new_client

    woken = []
    monkeypatch.setattr(hb.app.state.saver, "wake", lambda: woken.append(1))
    admin = new_client(hb.app)
    await login_as(admin, admin=True)
    r = await admin.put("/api/v1/settings", json={"homebox_url": "https://homebox.example.com/"})
    assert r.status_code == 200 and woken == [1]
    await admin.aclose()


# -- fix round 1 ---------------------------------------------------------------------------------


async def test_put_404_for_a_deleted_place_keeps_the_steps_and_the_item(world):
    w = world
    (did,) = await w.seed()
    other = w.fake.place("Cellar")
    w.fake.trees[w.cid].append(other)
    gone = []

    async def delete_place():
        if not gone:
            gone.append(1)
            w.fake.trees[w.cid][0]["children"].clear()

    w.fake.after_write = delete_place  # right after the item is made
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and "isn't in Homebox any more" in row["problem"]
    assert "Shed / Top" in row["problem"]
    assert (await w.steps(did))["create"] == "done"
    (made,) = w.items()
    w.fake.after_write = None
    await w.db.execute("UPDATE photo_groups SET place_id = ?", (other["id"],))
    await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    await save(w)
    assert (await w.draft(did))["state"] == "saved"
    assert [i["id"] for i in w.items()] == [made["id"]] and len(w.fake.posts) == 1
    assert made["parent"]["id"] == other["id"]


async def test_move_after_update_reaches_homebox(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    other = w.fake.place("Cellar")
    w.fake.trees[w.cid].append(other)
    real = HomeboxClient.attach_photo

    async def moved(self, *a, **kw):
        await w.db.execute("UPDATE photo_groups SET place_id = ?", (other["id"],))
        monkeypatch.setattr(HomeboxClient, "attach_photo", real)
        return await real(self, *a, **kw)

    monkeypatch.setattr(HomeboxClient, "attach_photo", moved)
    await save(w)
    (item,) = w.items()
    assert (await w.draft(did))["state"] == "saved"
    assert item["parent"]["id"] == other["id"] and len(w.fake.posts) == 1


async def test_move_of_a_partly_saved_draft_reaches_homebox_when_approved_again(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    other = w.fake.place("Cellar")
    w.fake.trees[w.cid].append(other)

    async def broken(self, *a, **kw):
        raise HomeboxUnavailable("x")

    monkeypatch.setattr(HomeboxClient, "attach_photo", broken)
    saver = w.saver()
    await save(w, saver)
    monkeypatch.undo()
    await w.db.execute("UPDATE photo_groups SET place_id = ?", (other["id"],))
    await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    await save(w)
    (item,) = w.items()
    assert item["parent"]["id"] == other["id"] and (await w.draft(did))["state"] == "saved"


async def test_left_over_timers_do_not_spin_the_loop(world):
    w = world
    (did,) = await w.seed()
    w.fake.down = True
    saver = w.saver()
    await save(w, saver)
    assert did in saver._later
    await w.db.execute("UPDATE drafts SET state = 'ready' WHERE id = ?", (did,))
    await saver.drain()
    assert did not in saver._later


async def test_second_saver_does_not_post_after_losing_the_claim(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    w.fake.drop_create = True
    saver = w.saver()
    await save(w, saver)
    w.fake.drop_create = False
    posts = len(w.fake.posts)
    w.clock.advance(40)
    real = Saver._find

    async def rival(client, marker):
        found = await real(client, marker)
        await w.db.execute(  # another process takes the second try
            "UPDATE save_steps SET started_at = '2999-01-01T00:00:00.000000Z' WHERE step = 'create'"
        )
        return found

    monkeypatch.setattr(Saver, "_find", staticmethod(rival))
    await saver.drain()
    assert len(w.fake.posts) == posts and (await w.draft(did))["state"] == "saving"


async def test_trouble_clock_survives_a_restart(world):
    w = world
    (did,) = await w.seed()
    w.fake.down = True
    await save(w)
    w.clock.advance(3601)
    again = w.saver()  # a new process: nothing in memory
    await again.drain()
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == GAVE_UP


async def test_bug_count_survives_a_restart(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def broken(self, *a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(HomeboxClient, "tags", broken)
    await save(w)
    for gap in (11, 61):
        w.clock.advance(gap)
        await w.saver().drain()
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == BUG
    assert await w.steps(did) == {}


async def test_adopted_item_gets_the_edited_values(world):
    w = world
    (did,) = await w.seed(name="Old name", quantity=1)
    w.fake.drop_create = False
    w.fake.lose_answer = True
    saver = w.saver()
    await save(w, saver)
    w.fake.lose_answer = False
    await w.db.execute(  # edited after the failed first try
        "UPDATE drafts SET value = json_set(value, '$.name', 'New name', '$.quantity', 5)"
    )
    w.clock.advance(40)
    await saver.drain()
    (item,) = w.items()
    assert item["name"] == "New name" and item["quantity"] == 5 and len(w.fake.posts) == 1


async def test_lost_access_needs_a_new_approval(world):
    w = world
    (did,) = await w.seed()

    async def lose_access():
        w.fake.keys[KEYS["Alex"]] = []

    w.fake.after_write = lose_access
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["approved_by"] is None
    assert await w.saver().save_session(SESSION) == 0


# -- final review fixes --------------------------------------------------------------------------


async def test_a_404_that_cannot_be_confirmed_keeps_the_steps_and_fails_clearly(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    gone = []

    async def delete_place():
        if not gone:
            gone.append(1)
            w.fake.trees[w.cid][0]["children"].clear()

    w.fake.after_write = delete_place
    real, real_update = HomeboxClient.item, HomeboxClient.update_item
    refused = []

    async def update(self, *a, **kw):
        try:
            return await real_update(self, *a, **kw)
        except HomeboxNotFound:
            refused.append(1)
            raise

    async def down(self, *a, **kw):
        if refused:  # the check that follows the 404
            raise HomeboxUnavailable("down")
        return await real(self, *a, **kw)

    monkeypatch.setattr(HomeboxClient, "update_item", update)
    monkeypatch.setattr(HomeboxClient, "item", down)
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "save_failed" and "isn't in Homebox any more" in row["problem"]
    assert (await w.steps(did))["create"] == "done"
    monkeypatch.setattr(HomeboxClient, "item", real)


async def test_claiming_a_draft_clears_old_trouble_and_bug_counts(world):
    w = world
    (did,) = await w.seed()
    await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    for step in ("trouble", "bug"):
        await w.db.execute(
            "INSERT INTO save_steps (draft_id, step, outcome, started_at, attempts) "
            "VALUES (?, ?, 'started', '2026-12-12T00:00:00Z', 5)",
            (did, step),
        )
    assert await w.saver().save_session(SESSION) == 1
    assert {"trouble", "bug"}.isdisjoint(await w.steps(did))


# -- issue 6: photos still being prepared, and a 404 that cannot be told apart -------------------


async def test_save_waits_for_photo_still_processing(world):
    w = world
    (did,) = await w.seed(photos=2)
    await w.db.execute("UPDATE photos SET state = 'stored' WHERE id = 'p1-1'")
    await save(w)
    assert (await w.draft(did))["state"] == "saving" and w.fake.uploads == []
    w.clock.advance(30)
    await w.db.execute("UPDATE photos SET state = 'ready' WHERE id = 'p1-1'")
    await w.saver().drain()
    row = await w.draft(did)
    assert row["state"] == "saved" and row["note"] is None
    assert names(w) == ["p1-0.jpg", "p1-1.jpg"]


async def test_gives_up_waiting_after_10_minutes(world):
    w = world
    (did,) = await w.seed(photos=2)
    await w.db.execute("UPDATE photos SET state = 'stored' WHERE id = 'p1-1'")
    saver = w.saver()
    await save(w, saver)
    w.clock.advance(PHOTO_WAIT_S - 1)
    await saver.drain()
    assert (await w.draft(did))["state"] == "saving"
    w.clock.advance(2)
    await saver.drain()
    row = await w.draft(did)
    assert row["state"] == "saved" and row["note"] == STILL_PREPARING.format(n=1)
    assert names(w) == ["p1-0.jpg"]


async def test_reopened_during_not_found_is_quiet(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def reopen(self, *a, **kw):
        await w.db.execute("UPDATE drafts SET state = 'ready' WHERE id = ?", (did,))
        raise HomeboxNotFound("gone")

    monkeypatch.setattr(HomeboxClient, "update_item", reopen)
    saver = w.saver()
    await saver.save_session(SESSION)
    await saver._run(did)  # nothing escapes
    assert (await w.draft(did))["state"] == "ready"


async def test_photo_deleted_during_not_found_fails_with_photo_gone(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def remove(self, *a, **kw):
        await w.db.execute("UPDATE photos SET deleted_at = ?", ("2026-12-12T11:00:00Z",))
        raise HomeboxNotFound("gone")

    monkeypatch.setattr(HomeboxClient, "update_item", remove)
    saver = w.saver()
    await saver.save_session(SESSION)
    await saver._run(did)  # the first run alone: no retry to hide a leak
    row = await w.draft(did)
    assert row["state"] == "save_failed" and row["problem"] == PHOTO_GONE


async def test_unusable_key_during_not_found_says_reconnect(world, monkeypatch):
    w = world
    (did,) = await w.seed()

    async def turn_down(self, *a, **kw):
        w.state.memberships.rejected.add(w.people["Alex"])
        raise HomeboxNotFound("gone")

    monkeypatch.setattr(HomeboxClient, "update_item", turn_down)
    await save(w)
    row = await w.draft(did)
    assert row["state"] == "saving" and row["problem"] == RECONNECT.format(name="Alex")


@pytest.mark.parametrize("unset", [False, True])
async def test_unusable_key_when_checking_the_item_says_reconnect_or_no_server(
    world, monkeypatch, unset
):
    w = world
    (did,) = await w.seed()

    async def gone(self, *a, **kw):
        raise HomeboxNotFound("gone")

    monkeypatch.setattr(HomeboxClient, "update_item", gone)  # after the item is made
    real = w.state.memberships.client
    seen = [0]

    async def client(user, cid):
        seen[0] += 1
        if seen[0] > 2:  # the check of the item: the key stopped working
            if unset:
                raise ApiError(409, "server_not_configured", "x")
            raise HomeboxUnauthorized("401")
        return await real(user, cid)

    async def read(self, *a, **kw):
        raise HomeboxUnauthorized("401")

    if unset:
        monkeypatch.setattr(w.state.memberships, "client", client)
    else:
        monkeypatch.setattr(HomeboxClient, "item", read)
    await save(w)
    row = await w.draft(did)
    want = NO_SERVER if unset else RECONNECT
    assert row["state"] == "saving" and row["problem"] == want.format(name="Alex")


# -- labels ---------------------------------------------------------------------------------------


def labels_on(w, *, fail=False):
    """Settings, an AI and a job queue for the Saver to ask for labels with."""
    import types

    from whatsit.settings import SettingsValues

    asked = []

    async def queue_label(*args):
        if fail:
            raise RuntimeError("down")
        asked.append(args)

    values = SettingsValues(labelmaker_url="https://l.example.com", labelmaker_key="k",
                            homebox_url="https://h.example.com")  # fmt: skip
    w.state.settings = types.SimpleNamespace(get=lambda: values)
    w.state.ai = types.SimpleNamespace(provider=lambda: object())
    w.state.jobs = types.SimpleNamespace(queue_label=queue_label)
    return asked


async def test_a_save_asks_for_its_label_as_the_approver(world):
    w = world
    asked = labels_on(w)
    (did,) = await w.seed(by="Bea")
    await save(w)
    assert (await w.draft(did))["state"] == "saved"
    assert [(a[0], a[4]) for a in asked] == [(did, w.people["Bea"])]
    assert (await w.db.fetchone("SELECT state FROM labels WHERE draft_id = ?", (did,)))[
        "state"
    ] == "designing"


async def test_a_label_problem_never_fails_a_save(world):
    w = world
    labels_on(w, fail=True)
    (did,) = await w.seed()
    await save(w)
    assert (await w.draft(did))["state"] == "saved" and len(w.items()) == 1
    assert (await w.steps(did))["done"] == "done"
