from datetime import UTC, datetime, timedelta

import pytest
import respx
from fake_homebox import HB, FakeHomebox, new_id

from whatsit.find.shortlist import find_tokens, place_path, place_paths, suspects
from whatsit.homebox_client import HomeboxClient
from whatsit.schemas import Place

KEY = "key-secret-123"
DAY = datetime(2026, 6, 10, tzinfo=UTC)


def stamp(days: float) -> str:
    return (DAY + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def world():
    with respx.mock(assert_all_called=False) as mock:
        fake = FakeHomebox(mock)
        cid = fake.collection(KEY, "Home")
        yield fake, cid, HomeboxClient(HB, KEY, cid)


def add(fake, cid, name, days=0, **fields) -> str:
    item_id = new_id()
    fake.items.setdefault(cid, {})[item_id] = {
        "id": item_id,
        "name": name,
        "createdAt": stamp(days),
        "archived": False,
        "manufacturer": "",
        "modelNumber": "",
        "serialNumber": "",
        "description": "",
        **fields,
    }
    return item_id


def test_tokens_model_maker_text_words_name_order():
    got = find_tokens("Drill", "Bosch", "GSR120", ["Cordless"], ["power tool"])
    assert got == ["GSR120", "Bosch", "Cordless", "power tool", "Drill"]


def test_tokens_dedup_casefold_and_length():
    got = find_tokens("BOSCH", "Bosch", "ab", ["BOSCH", "x" * 41], ["drill", "  "])
    assert got == ["Bosch", "drill"]
    many = find_tokens("", "", "", [], [f"word{i}x" for i in range(30)])
    assert len(many) == 10


async def test_no_tokens_no_search(world):
    fake, cid, client = world
    add(fake, cid, "Drill")
    before = len(fake.calls_with(KEY))
    assert await suspects(client, []) == []
    assert len(fake.calls_with(KEY)) == before


async def test_suspects_scored_by_hits_ties_newest(world):
    fake, cid, client = world
    both = add(fake, cid, "Bosch drill", 0, manufacturer="Bosch", description="Blue")
    newer = add(fake, cid, "Bosch saw", 5)
    older = add(fake, cid, "Drill bit", -5)
    got = await suspects(client, ["Bosch", "drill"])
    assert [s.item_id for s in got] == [both, newer, older]
    assert [s.ref for s in got] == ["s1", "s2", "s3"]
    assert got[0].manufacturer == "Bosch" and got[0].description == "Blue"


async def test_archived_left_out(world):
    fake, cid, client = world
    add(fake, cid, "Old drill", archived=True)
    keep = add(fake, cid, "New drill")
    assert [s.item_id for s in await suspects(client, ["drill"])] == [keep]


async def test_capped_at_20(world):
    fake, cid, client = world
    for n in range(25):
        add(fake, cid, f"Tool{n:02d}", n)
    got = await suspects(client, ["Tool0", "Tool1", "Tool2"], limit=20)
    assert len(got) == 20
    assert len(await suspects(client, ["Tool"], limit=3)) == 3


async def test_item_gone_after_search_dropped(world):
    fake, cid, client = world
    gone = add(fake, cid, "Gone drill", 1)
    stay = add(fake, cid, "Stay drill", 0)
    real = client.search_items

    async def search(q, limit=10):
        rows = await real(q, limit)
        fake.items[cid].pop(gone, None)
        return rows

    client.search_items = search
    assert [s.item_id for s in await suspects(client, ["drill"])] == [stay]


TREE_ = [Place(id="g", name="Garage", children=[Place(id="s", name="Shelf A", children=[])])]

TREE = place_paths(TREE_)


def test_path_from_location_tree():
    item = {"location": {"id": "s", "name": "Shelf A"}}
    assert place_path(TREE, item) == ["Garage", "Shelf A"]
    assert place_path(TREE, {"parent": {"id": "g"}}) == ["Garage"]


def test_path_through_parent_item():
    item = {"location": {"id": "s"}, "parent": {"id": "box", "name": "Red toolbox"}}
    assert place_path(TREE, item) == ["Garage", "Shelf A", "Red toolbox"]


def test_unknown_place_is_empty_path():
    assert place_path(TREE, {"location": {"id": "gone"}}) == []
    assert place_path(TREE, {}) == []
    assert place_path(TREE, {"parent": {"id": "box", "name": "Box"}}) == []


async def test_path_through_nested_items(world):
    fake, cid, client = world
    shelf = fake.place("Shelf")
    fake.trees[cid] = [shelf]
    box, tin, drill = new_id(), new_id(), new_id()
    here = {"id": shelf["id"]}
    for item_id, name, parent in ((box, "Box", None), (tin, "Tin", box), (drill, "Drill", tin)):
        fake.items.setdefault(cid, {})[item_id] = {
            "id": item_id, "name": name, "location": here, "archived": False,
            "createdAt": stamp(0), "manufacturer": "", "modelNumber": "", "description": "",
            "parent": {"id": parent, "name": {box: "Box", tin: "Tin"}[parent]} if parent else None,
        }  # fmt: skip
    found = await suspects(client, ["Drill"])
    assert [s.place for s in found] == [["Shelf", "Box", "Tin"]]


async def test_tree_walked_once_per_shortlist(world, monkeypatch):
    fake, cid, client = world
    fake.trees[cid] = [fake.place("Garage")]
    for n in range(25):
        add(fake, cid, f"Tool{n:02d}", n)
    walks = []
    real = place_paths

    def spy(tree):
        walks.append(1)
        return real(tree)

    monkeypatch.setattr("whatsit.find.shortlist.place_paths", spy)
    assert len(await suspects(client, ["Tool0", "Tool1", "Tool2"])) == 20
    assert len(walks) == 1
