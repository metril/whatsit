"""Scan a label: a Homebox location or item link in a picture, nothing stored."""

import json

from codes_kit import code_jpeg
from fake_homebox import HB
from pictures import jpeg
from shoot import second_person


def scan(hb, data, client=None, cid=None):
    return (client or hb.client).post(
        f"/api/v1/collections/{cid or hb.collection}/scan", content=data
    )


def stocked(hb):
    shed = hb.fake.place("Shed")
    bin_ = hb.fake.place("Bin 4")
    hb.fake.trees[hb.collection].append(hb.fake.place("Garage", [shed, bin_]))
    item = {
        "id": "00000000-0000-0000-0000-00000000e001", "name": "Mallet", "assetId": "000-123",
        "parent": {"id": bin_["id"], "name": "Bin 4"}, "attachments": [], "archived": False,
        "createdAt": "2026-01-01T00:00:01Z",
    }  # fmt: skip
    hb.fake.items.setdefault(hb.collection, {})[item["id"]] = item
    return bin_, item


async def test_scan_location_link_gives_place(hb):
    bin_, _ = stocked(hb)
    link = f"{HB}/location/{bin_['id']}"
    r = await scan(hb, code_jpeg(link))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["codes"] == [link] and body["item"] is None
    assert body["place"]["id"] == bin_["id"] and body["place"]["name"] == "Bin 4"
    assert hb.fake.puts == [] and hb.fake.posts == []


async def test_scan_item_link_gives_item(hb):
    bin_, item = stocked(hb)
    for link in (f"{HB}/item/{item['id']}", f"{HB}/a/000-123"):
        body = (await scan(hb, code_jpeg(link))).json()
        assert body["place"] is None, link
        assert body["item"] == {
            "id": item["id"],
            "name": "Mallet",
            "place": "Bin 4",
            "url": f"{HB}/item/{item['id']}",
        }
    # a link to a place, found by its id through the item route, is a place all the same
    row = (await scan(hb, code_jpeg(f"{HB}/item/{bin_['id']}"))).json()
    assert row["place"]["id"] == bin_["id"] and row["item"] is None


async def test_scan_other_host_ignored(hb):
    bin_, _ = stocked(hb)
    hb.fake.calls.clear()
    for link in (f"https://evil.example.org/location/{bin_['id']}", "just some words",
                 f"{HB}.evil.example.org/location/{bin_['id']}"):  # fmt: skip
        body = (await scan(hb, code_jpeg(link))).json()
        assert body["place"] is None and body["item"] is None and body["codes"] == [link]
    body = (await scan(hb, jpeg())).json()
    assert body == {"codes": [], "place": None, "item": None}
    assert not [c for c in hb.fake.calls if c[1].startswith("/v1/entities")]


async def test_scan_is_member_only(hb):
    bin_, _ = stocked(hb)
    bea, _ = await second_person(hb)
    hb.fake.keys["bea-key-0002"].clear()  # she is not in the collection after all
    data = code_jpeg(f"{HB}/location/{bin_['id']}")
    r = await scan(hb, data, bea)
    assert r.status_code == 404
    other = (await scan(hb, data, bea, cid="00000000-0000-0000-0000-00000000cccc")).json()
    assert r.json() == other
    assert json.dumps(r.json()).find("Bin 4") < 0
