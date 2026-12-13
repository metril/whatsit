"""Tidy's first step: pick items, worst first, with code alone."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from conftest import new_client
from fake_ai import FindFake
from fake_homebox import new_id
from shoot import second_person

from whatsit.cleanup import Cleaner
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxUnavailable
from whatsit.schemas import TidyIn
from whatsit.spending import stamp, utc_now
from whatsit.tidy.pick import needs, preview, start

STRANGER = "00000000-0000-0000-0000-00000000cccc"
RECORDED = json.loads((Path(__file__).parent / "homebox_item_0271.json").read_text())
FULL = {"tags": [{"id": "t"}], "description": "Steel head.", "manufacturer": "Bosch"}


def tidy_url(cid) -> str:
    return f"/api/v1/collections/{cid}/tidy"


def put(hb, name, place=None, **fields) -> str:
    item_id = new_id()
    hb.fake.items.setdefault(hb.collection, {})[item_id] = {
        "id": item_id, "name": name, "createdAt": "2026-06-10T00:00:00Z", "archived": False,
        "tags": [], "description": "", **fields,
        **({"location": {"id": place["id"]}} if place else {}),
    }  # fmt: skip
    return item_id


def client_of(hb) -> HomeboxClient:
    return HomeboxClient("https://homebox.example.com", hb.key, hb.collection)


async def ready_ai(hb, **settings):
    provider = FindFake()
    hb.app.state.ai._provider_for = lambda values: provider
    await hb.app.state.settings.update({"ai_provider": "anthropic", **settings})
    return provider


def test_vague_names_score_highest():
    def score(name):
        return needs({"name": name, **FULL})

    for vague in ("ab", "IMG_1234", "dsc0042", "12345", "stuff", "Untitled", "Misc 2", "THING"):
        assert score(vague) == (3, ["vague name"]), vague
    for fine in ("Cordless drill", "Tape", "Bosch GSR120"):
        assert score(fine) == (0, []), fine
    worst = needs({"name": "IMG_1", "tags": [], "description": ""})
    assert worst[0] > needs({"name": "Drill", "tags": [], "description": ""})[0]


def test_no_tags_and_empty_description_score():
    assert needs({"name": "Cordless drill", "tags": [], "description": "x"}) == (2, ["no tags"])
    assert needs({"name": "Cordless drill", "tags": [{"id": "t"}], "description": " "}) == (
        1,
        ["empty description"],
    )
    both = needs({"name": "Cordless drill", "tags": [], "description": ""})
    assert both == (3, ["no tags", "empty description"])
    # maker and model are only known on an opened item: a list row says nothing about them
    bare = {"name": "Cordless drill", **FULL, "manufacturer": "", "modelNumber": ""}
    assert needs(bare) == (1, ["no maker or model"])
    assert needs({**bare, "modelNumber": "GSR120"}) == (0, [])


async def test_archived_left_out(hb):
    put(hb, "IMG_1")
    gone = put(hb, "IMG_2", archived=True)
    got, *_ = await preview(client_of(hb), [], None, True, None)
    assert [c.name for c in got] == ["IMG_1"]
    assert gone not in [c.id for c in got]
    assert all(("includeArchived", "true") not in q for q in hb.fake.list_queries)


async def test_place_includes_places_inside(hb):
    shelf = hb.fake.place("Shelf A")
    garage = hb.fake.place("Garage", [shelf])
    shed = hb.fake.place("Shed")
    hb.fake.trees[hb.collection] = [garage, shed]
    a, b, c = put(hb, "IMG_1", garage), put(hb, "IMG_2", shelf), put(hb, "IMG_3", shed)
    client = client_of(hb)
    tree = await client.places()
    both, total, *_ = await preview(client, tree, garage["id"], True, None)
    assert {x.id for x in both} == {a, b} and total == 2
    assert next(x for x in both if x.id == b).place == ["Garage", "Shelf A"]
    only, *_ = await preview(client, tree, garage["id"], False, None)
    assert [x.id for x in only] == [a]
    everything, *_ = await preview(client, tree, None, True, None)
    assert {x.id for x in everything} == {a, b, c}
    searched, *_ = await preview(client, tree, None, True, "IMG_3")
    assert [x.id for x in searched] == [c]


async def test_preview_orders_worst_first(hb):
    put(hb, "Cordless drill", tags=[{"id": "t"}], description="Steel.", manufacturer="Bosch")
    worst = put(hb, "IMG_9")
    middle = put(hb, "Cordless saw")
    got, *_ = await preview(client_of(hb), [], None, True, None)
    assert got[0].id == worst and got[0].score == 6 and got[0].reasons[0] == "vague name"
    assert got[1].id == middle and got[2].score == 0


async def test_preview_capped_at_200_reads_at_most_2000(hb):
    for i in range(2150):
        put(hb, f"IMG_{i}")
    hb.fake.list_queries.clear()
    got, total, *_ = await preview(client_of(hb), [], None, True, None)
    assert len(got) == 200 and total == 2150
    reads = hb.fake.list_queries
    assert len(reads) == 20 and all(("pageSize", "100") in q for q in reads)


async def test_items_in_sends_each_place_as_its_own_parent_ids(hb):
    one, two = hb.fake.place("A"), hb.fake.place("B")
    hb.fake.trees[hb.collection] = [one, two]
    put(hb, "x", one)
    rows, total = await client_of(hb).items_in([one["id"], two["id"]], "x", page=1, size=50)
    assert total == 1 and len(rows) == 1
    query = hb.fake.list_queries[-1]
    assert [v for k, v in query if k == "parentIds"] == [one["id"], two["id"]]
    assert ("q", "x") in query and ("page", "1") in query and ("pageSize", "50") in query
    assert not any(k == "isLocation" for k, _ in query)  # items only is Homebox's default


async def test_preview_calls_no_ai(hb):
    provider = await ready_ai(hb)
    put(hb, "IMG_1")
    r = await hb.client.post(tidy_url(hb.collection) + "/preview", json={"inside": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1 and body["items"][0]["reasons"][0] == "vague name"
    assert provider.sent == []
    assert await hb.app.state.db.fetchall("SELECT * FROM ai_usage") == []


async def test_start_capped_at_25(hb):
    await ready_ai(hb)
    ids = [put(hb, f"IMG_{i}") for i in range(26)]
    state = hb.app.state
    with pytest.raises(ApiError) as caught:
        await start(state, hb.user, hb.collection, TidyIn(item_ids=ids, photos=False, places=False))
    assert caught.value.status == 422 and caught.value.code == "too_many"
    assert caught.value.message == "Up to 25 items at a time."
    tidy = await start(
        state, hb.user, hb.collection, TidyIn(item_ids=ids[:25], photos=False, places=False)
    )
    assert len(tidy.items) == 25 and {i.state for i in tidy.items} == {"queued"}
    assert [i.item_id for i in tidy.items] == ids[:25]
    assert tidy.photos is False and tidy.places is False


async def test_start_skips_items_already_open(hb):
    await ready_ai(hb)
    a, b, c = (put(hb, f"IMG_{i}") for i in range(3))
    state = hb.app.state
    first = await start(
        state, hb.user, hb.collection, TidyIn(item_ids=[a, b], photos=True, places=False)
    )
    second = await start(
        state, hb.user, hb.collection, TidyIn(item_ids=[b, c], photos=False, places=True)
    )
    assert [i.item_id for i in first.items] == [a, b]
    assert [i.item_id for i in second.items] == [c]
    with pytest.raises(ApiError) as caught:
        await start(
            state, hb.user, hb.collection, TidyIn(item_ids=[a, c], photos=False, places=False)
        )
    assert caught.value.status == 409 and caught.value.code == "already_open"
    rows = await state.db.fetchall("SELECT item_id FROM tidy_items")
    assert sorted(r["item_id"] for r in rows) == sorted([a, b, c])


async def test_start_refused_while_lastingly_paused(hb):
    provider = await ready_ai(hb)
    item = put(hb, "IMG_1")
    body = TidyIn(item_ids=[item], photos=False, places=False)
    jobs = hb.app.state.jobs
    jobs._close("limit", None, jobs._fp())
    with pytest.raises(ApiError) as caught:
        await start(hb.app.state, hb.user, hb.collection, body)
    assert caught.value.status == 409 and caught.value.code == "ai_paused"
    assert await hb.app.state.db.fetchall("SELECT * FROM tidies") == []
    soon = jobs.now() + timedelta(minutes=5)
    jobs._close("busy", soon, jobs._fp())  # a busy pause that still holds blocks
    with pytest.raises(ApiError):
        await start(hb.app.state, hb.user, hb.collection, body)
    jobs._close("busy", jobs.now() - timedelta(minutes=1), jobs._fp())  # past its time: one try
    tidy = await start(hb.app.state, hb.user, hb.collection, body)
    assert len(tidy.items) == 1 and provider.sent == []


async def test_stranger_gets_404_before_homebox(hb):
    await ready_ai(hb)
    item = put(hb, "IMG_1")
    hb.fake.calls.clear()
    for path, body in (
        ("/preview", {"inside": True}),
        ("", {"item_ids": [item], "photos": False, "places": False}),
    ):
        r = await hb.client.post(tidy_url(STRANGER) + path, json=body)
        assert r.status_code == 404, r.text
    bea, _ = await second_person(hb)
    hb.fake.keys["bea-key-0002"] = []  # she can reach nothing now
    r = await bea.post(tidy_url(hb.collection) + "/preview", json={"inside": True})
    assert r.status_code == 404
    assert not [c for c in hb.fake.calls if c[1].startswith("/v1/entities")]
    r = await new_client(hb.app).post(tidy_url(hb.collection) + "/preview", json={"inside": True})
    assert r.status_code == 401


async def test_route_start_gives_201_and_a_tidy(hb):
    await ready_ai(hb)
    item = put(hb, "IMG_1")
    r = await hb.client.post(
        tidy_url(hb.collection), json={"item_ids": [item], "photos": False, "places": True}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["collection_id"] == hb.collection and body["places"] is True
    assert body["items"][0]["item_id"] == item and body["items"][0]["state"] == "queued"
    too_many = await hb.client.post(
        tidy_url(hb.collection),
        json={"item_ids": [new_id() for _ in range(26)], "photos": False, "places": False},
    )
    assert too_many.status_code == 422 and too_many.json()["error"]["code"] == "too_many"


async def test_main_photo_none_without_primary(hb):
    client = client_of(hb)
    assert await client.main_photo({"id": new_id(), "name": "x"}) is None
    assert await client.main_photo({"id": new_id(), "attachments": []}) is None
    link = {"id": new_id(), "type": "receipt", "primary": False, "mimeType": "link/url"}
    other = {"id": new_id(), "type": "photo", "primary": False, "mimeType": "image/png"}
    item = {"id": new_id(), "attachments": [link, other]}
    hb.fake.calls.clear()
    assert await client.main_photo(item) is None
    assert not [c for c in hb.fake.calls if c[0] == "GET"]  # nothing was asked for


async def test_main_photo_downloads_the_primary_as_recorded(hb):
    primary = next(a for a in RECORDED["attachments"] if a["primary"] and a["type"] == "photo")
    item_id = new_id()
    stored = {**RECORDED, "id": item_id, "attachments": [dict(primary)]}
    hb.fake.items.setdefault(hb.collection, {})[item_id] = stored
    hb.fake.files[primary["id"]] = b"\xff\xd8photo"
    hb.fake.calls.clear()
    assert await client_of(hb).main_photo(stored) == b"\xff\xd8photo"
    assert hb.fake.calls[-1][:2] == ("GET", f"/v1/entities/{item_id}/attachments/{primary['id']}")
    hb.fake.files.clear()  # the file is gone: Homebox answers 500, and that is no photo
    assert await client_of(hb).main_photo(stored) is None
    hb.fake.files[primary["id"]] = b"<html>sign in</html>"  # not an image: no photo
    assert await client_of(hb).main_photo(stored) is None
    stored["attachments"] = []  # the attachment itself is gone
    gone = {**stored, "attachments": [dict(primary)]}
    assert await client_of(hb).main_photo(gone) is None


async def test_main_photo_link_is_skipped_and_redirect_is_no_photo(hb):
    item_id, aid = new_id(), new_id()
    link = {"id": aid, "type": "photo", "primary": True, "mimeType": "link/url", "path": "/x"}
    stored = {"id": item_id, "attachments": [link]}
    hb.fake.items.setdefault(hb.collection, {})[item_id] = stored
    hb.fake.calls.clear()
    assert await client_of(hb).main_photo(stored) is None
    assert not [c for c in hb.fake.calls if c[0] == "GET"]  # a link is never downloaded
    link["mimeType"] = "image/png"  # but if it is one and Homebox redirects: no photo too
    link["path"] = "/x"
    stored["attachments"] = [{**link}]
    hb.fake.items[hb.collection][item_id]["attachments"][0]["mimeType"] = "link/url"
    assert await client_of(hb).main_photo({**stored, "attachments": [{**link}]}) is None


async def test_main_photo_connection_failure_stays_unavailable(hb):
    primary = {"id": new_id(), "type": "photo", "primary": True, "mimeType": "image/png"}
    item = {"id": new_id(), "attachments": [primary]}
    hb.fake.down = False
    hb.fake.forced = httpx.ConnectError("no route")
    with pytest.raises(HomeboxUnavailable):
        await client_of(hb).main_photo(item)


async def test_cleanup_drops_tidies_30_days_after_touched_at(hb):
    db = hb.app.state.db
    now = utc_now()
    for tid, age in (("old", 31), ("new", 29)):
        await db.execute(
            "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, "
            "touched_at) VALUES (?, ?, ?, 0, 0, ?, ?)",
            (tid, hb.user.id, hb.collection, utcnow(), stamp(now - timedelta(days=age))),
        )
        await db.execute(
            "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, "
            "position, state) VALUES (?, ?, ?, ?, ?, 'x', 0, 'saved')",
            (new_id(), tid, hb.user.id, hb.collection, new_id()),
        )
    await Cleaner(hb.app.state, clock=lambda: now).sweep()
    assert [r["id"] for r in await db.fetchall("SELECT id FROM tidies")] == ["new"]
    assert len(await db.fetchall("SELECT * FROM tidy_items")) == 1


async def test_start_leaves_out_archived_places_and_other_collections(hb):
    await ready_ai(hb)
    shelf = hb.fake.place("Shelf")
    hb.fake.trees[hb.collection] = [shelf]
    good = put(hb, "IMG_1")
    archived = put(hb, "IMG_2", archived=True)
    other = new_id()
    hb.fake.items.setdefault(new_id(), {})[other] = {"id": other, "name": "x"}
    body = TidyIn(item_ids=[archived, shelf["id"], other, good], photos=False, places=False)
    tidy = await start(hb.app.state, hb.user, hb.collection, body)
    assert [i.item_id for i in tidy.items] == [good]


async def test_start_race_one_wins_other_is_already_open(hb):
    import asyncio

    await ready_ai(hb)
    ids = [put(hb, f"IMG_{i}") for i in range(3)]
    body = TidyIn(item_ids=ids, photos=False, places=False)
    got = await asyncio.gather(
        start(hb.app.state, hb.user, hb.collection, body),
        start(hb.app.state, hb.user, hb.collection, body),
        return_exceptions=True,
    )
    wins = [g for g in got if not isinstance(g, BaseException)]
    errs = [g for g in got if isinstance(g, ApiError)]
    assert len(wins) == 1 and len(errs) == 1 and errs[0].code == "already_open"
    assert len(await hb.app.state.db.fetchall("SELECT id FROM tidies")) == 1


async def test_preview_includes_items_inside_items(hb):
    shelf = hb.fake.place("Shelf")
    hb.fake.trees[hb.collection] = [shelf]
    box = put(hb, "Box", shelf)
    tin = put(hb, "Tin", parent={"id": box})
    deeper = put(hb, "Lid", parent={"id": tin})
    elsewhere = put(hb, "Other")
    client = client_of(hb)
    got, total, *_ = await preview(client, await client.places(), shelf["id"], True, None)
    assert {x.id for x in got} == {box, tin, deeper} and total == 3 and elsewhere not in got
    searched, *_ = await preview(client, await client.places(), shelf["id"], True, "Tin")
    assert [x.id for x in searched] == [tin]


async def test_preview_total_exact_past_2000_across_chunks(hb):
    rooms = [hb.fake.place(f"P{i}") for i in range(60)]
    hb.fake.trees[hb.collection] = [hb.fake.place("Root", rooms)]
    root = hb.fake.trees[hb.collection][0]
    for i in range(2150):
        put(hb, f"IMG_{i}", rooms[i % 60])
    client = client_of(hb)
    got, total, *_ = await preview(client, await client.places(), root["id"], True, None)
    assert len(got) == 200 and total == 2150
    got, total, *_ = await preview(client, await client.places(), root["id"], True, "IMG_")
    assert len(got) == 200 and total == 2150


async def test_preview_past_the_cap_reuses_counts_it_has_read(hb):
    rooms = [hb.fake.place(f"P{i}") for i in range(60)]
    hb.fake.trees[hb.collection] = [hb.fake.place("Root", rooms)]
    root = hb.fake.trees[hb.collection][0]
    for i in range(2150):
        put(hb, f"IMG_{i}", rooms[i % 60])
    client = client_of(hb)
    tree = await client.places()
    hb.fake.list_queries.clear()
    _, total, *_ = await preview(client, tree, root["id"], True, None)
    reads = hb.fake.list_queries
    counts = [q for q in reads if ("pageSize", "1") in q]
    pages = [q for q in reads if ("pageSize", "100") in q]
    assert total == 2150
    assert len(pages) <= 22  # the places' own pages, read once
    assert len(counts) <= 2150 // 50  # only the items found, 50 to a read; not the places again


async def test_preview_says_when_the_total_is_only_a_lower_bound(hb):
    rooms = [hb.fake.place(f"P{i}") for i in range(60)]
    hb.fake.trees[hb.collection] = [hb.fake.place("Root", rooms)]
    root = hb.fake.trees[hb.collection][0]
    for i in range(2150):
        put(hb, f"IMG_{i}", rooms[i % 60])
    client = client_of(hb)
    tree = await client.places()
    _, _, capped = await preview(client, tree, root["id"], True, None)
    assert capped
    _, _, capped = await preview(client, tree, rooms[0]["id"], True, None)
    assert not capped


async def test_capped_counts_run_a_few_at_a_time(hb, monkeypatch):
    import whatsit.tidy.pick as pick

    rooms = [hb.fake.place(f"P{i}") for i in range(60)]
    hb.fake.trees[hb.collection] = [hb.fake.place("Root", rooms)]
    root = hb.fake.trees[hb.collection][0]
    for i in range(2150):
        put(hb, f"IMG_{i}", rooms[i % 60])
    client = client_of(hb)
    tree = await client.places()
    now = peak = 0
    real = pick._count

    async def watched(*args):
        nonlocal now, peak
        now += 1
        peak = max(peak, now)
        try:
            await asyncio.sleep(0)
            return await real(*args)
        finally:
            now -= 1

    monkeypatch.setattr(pick, "_count", watched)
    await preview(client, tree, root["id"], True, None)
    assert 0 < peak <= pick.COUNTS_AT_ONCE
