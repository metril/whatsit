import json
import logging
from pathlib import Path

import httpx
import pytest
import respx
from fake_homebox import HB, FakeHomebox

from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxUnavailable,
    NewItem,
    UploadTooLarge,
    attachment_names,
    put_body,
)
from whatsit.services import send

KEY = "key-secret-123"
# A real GET /v1/entities/{id} from the pinned 0.27.1 image (fake values only). It has no
# `locationId`: Homebox sends `parent` and `location`. Tests that need one add it below.
REAL = json.loads((Path(__file__).parent / "homebox_item_0271.json").read_text())
CURRENT = {**REAL, "locationId": REAL["parent"]["id"]}
DROPPED = {
    "createdAt", "updatedAt", "attachments", "children", "imageId", "thumbnailId",
    "location", "parent", "entityType", "tags",
}  # fmt: skip


@pytest.fixture
def fake():
    with respx.mock(assert_all_called=False) as mock:
        yield FakeHomebox(mock)


def setup(fake):
    cid = fake.collection(KEY, "Home", tree=[fake.place("Garage")])
    return cid, HomeboxClient(HB, KEY, cid), fake.trees[cid][0]["id"]


def new(parent: str) -> NewItem:
    return NewItem("Drill", "18 V", 2, parent, "Example Tools", "DX-18", ["t1"])


def test_put_sends_everything_back():
    body = put_body(CURRENT, {})
    for key, value in CURRENT.items():
        if key not in DROPPED:
            assert body[key] == value
    assert body["locationId"] == CURRENT["locationId"]
    assert body["assetId"] == "000-002" and body["soldDate"] == "2026-02-03"
    assert body["purchaseDate"] == "2024-05-01" and body["warrantyExpires"] == "2030-05-01"
    assert body["syncChildEntityLocations"] is False
    assert body["fields"] == CURRENT["fields"]
    assert not DROPPED & body.keys()
    assert body["parentId"] == CURRENT["parent"]["id"]
    assert body["entityTypeId"] == CURRENT["entityType"]["id"]
    assert body["tagIds"] == [CURRENT["tags"][0]["id"]]
    assert put_body(CURRENT, {"name": "New"})["name"] == "New"
    assert put_body({**CURRENT, "extra": 1}, {})["extra"] == 1


def test_put_without_location_sends_none():
    current = REAL
    assert "locationId" not in current
    assert "locationId" not in put_body(current, {})
    assert "locationId" not in put_body({**current, "locationId": None}, {})
    assert put_body(current, {})["parentId"] == current["parent"]["id"]


async def test_create_body_shape(fake):
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    assert not [c for c in fake.calls if c[1] == "/v1/entity-types"]
    assert fake.posts == [
        {
            "name": "Drill",
            "description": "18 V",
            "quantity": 2,
            "parentId": parent,
            "manufacturer": "Example Tools",
            "modelNumber": "DX-18",
            "tagIds": ["t1"],
        }  # fmt: skip
    ]
    assert item_id in fake.items[cid]
    assert (await client.item(item_id))["name"] == "Drill"


async def test_lost_create_is_maybe_done(fake):
    _, client, parent = setup(fake)
    fake.lose_answer = True
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.create_item(new(parent))
    assert exc.value.maybe_done
    fake.lose_answer = False
    fake.override = lambda r: (
        httpx.Response(200, json=[{"id": "t", "isLocation": False}])
        if r.url.path.endswith("entity-types")
        else httpx.Response(201, json={"id": "nope"})
    )
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.create_item(new(parent))
    assert exc.value.maybe_done


async def test_update_puts_the_whole_item(fake):
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    fake.items[cid][item_id]["locationId"] = parent  # an own location, as an item in an item has
    current = await client.item(item_id)
    await client.update_item(item_id, current, {"name": "Renamed"})
    assert fake.puts[0]["name"] == "Renamed" and fake.puts[0]["locationId"] == parent
    assert fake.puts[0]["parentId"] == parent


async def test_413_is_upload_too_large(fake):
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    fake.upload_limit = 10
    with pytest.raises(UploadTooLarge):
        await client.attach_photo(item_id, "a.jpg", b"x" * 100, primary=True)


async def test_attach_is_multipart_with_primary(fake):
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    await client.attach_photo(item_id, "a.jpg", b"JPEGDATA", primary=True)
    up = fake.uploads[0]
    assert up["content_type"].startswith("multipart/form-data")
    assert up["name"] == "a.jpg" and up["type"] == "photo" and up["primary"] == "true"
    assert b"JPEGDATA" in up["raw"] and b'name="file"' in up["raw"]
    assert attachment_names(await client.item(item_id)) == {"a.jpg"}
    assert attachment_names({}) == set()


async def test_newest_includes_archived(fake):
    cid, client, parent = setup(fake)
    first = await client.create_item(new(parent))
    second = await client.create_item(new(parent))
    fake.items[cid][first]["archived"] = True
    rows = await client.newest_items()
    assert [r["id"] for r in rows] == [second, first]
    assert len(await client.newest_items(limit=1)) == 1


async def test_send_still_returns_status_and_body(fake):
    fake.keys[KEY] = []
    status, body = await send("GET", f"{HB}/api/v1/status", name="Homebox", credential="key")
    assert status == 200 and b"0.27.1" in body
    status, body = await send(
        "POST", f"{HB}/api/x", name="Homebox", credential="key",
        files={"file": ("a.jpg", b"x", "image/jpeg")}, data={"a": "b"},
    )  # fmt: skip
    assert status in (401, 404)
    sent = fake.requests[-1]
    assert sent.headers["content-type"].startswith("multipart/form-data")
    assert b'filename="a.jpg"' in sent.content and b"image/jpeg" in sent.content


async def test_key_never_in_errors_or_logs(fake, caplog):
    caplog.set_level(logging.DEBUG)
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    fake.upload_limit = 1
    with pytest.raises(UploadTooLarge) as exc:
        await client.attach_photo(item_id, "a.jpg", b"xx", primary=False)
    fake.upload_limit = None
    fake.fail_after_write = True
    with pytest.raises(HomeboxUnavailable) as exc2:
        await client.attach_photo(item_id, "a.jpg", b"xx", primary=False)
    for text in (str(exc.value), str(exc2.value), repr(client), caplog.text):
        assert KEY not in text


async def test_update_then_read_shows_the_change(fake):
    cid, client, parent = setup(fake)
    item_id = await client.create_item(new(parent))
    await client.update_item(item_id, await client.item(item_id), {"name": "Renamed"})
    assert (await client.item(item_id))["name"] == "Renamed"


async def test_newest_order_holds_past_a_hundred_items(fake):
    cid, client, parent = setup(fake)
    ids = [await client.create_item(new(parent)) for _ in range(105)]
    rows = await client.newest_items(limit=3)
    assert [r["id"] for r in rows] == ids[:-4:-1]
