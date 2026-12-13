"""Chat's storage and its three read tools: bounded, inside one collection, nothing written."""

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import age_memberships
from fake_homebox import new_id
from shoot import second_person

from whatsit.chat.reads import Reads, row_for_ai
from whatsit.chat.schema import MAX_READS, PLACE_ROWS, Ledger, Read
from whatsit.chat.store import new_chat, own_chat
from whatsit.cleanup import Cleaner
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient
from whatsit.schemas import Tag
from whatsit.spending import stamp, utc_now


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


def ledger() -> Ledger:
    return Ledger(items={}, places={}, tags={}, used=0)


async def reads_of(hb, tags=None) -> Reads:
    client = client_of(hb)
    return Reads(client, await client.places(), tags)


def search(q) -> Read:
    return Read(tool="search", arg=q)


async def test_search_read_returns_refs_without_ids(hb):
    shelf = hb.fake.place("Shelf A")
    hb.fake.trees[hb.collection] = [hb.fake.place("Garage", [shelf])]
    shelf = hb.fake.trees[hb.collection][0]["children"][0]
    a = put(hb, "Hot glue gun", shelf, quantity=2)
    reads, led = await reads_of(hb), ledger()
    out = await reads.run(led, search("glue"))
    (row,) = out["items"]
    assert row["ref"] == "i1" and led.items["i1"]["id"] == a and led.used == 1
    assert row["name"] == "Hot glue gun" and row["place"] == ["Garage", "Shelf A"]
    assert "id" not in row and a not in repr(out)
    again = await reads.run(led, search("glue"))  # the same item keeps its ref
    assert again["items"][0]["ref"] == "i1" and len(led.items) == 1


async def test_place_read_includes_places_inside_capped_50(hb):
    shelf = hb.fake.place("Shelf A")
    garage = hb.fake.place("Garage", [shelf])
    shed = hb.fake.place("Shed")
    hb.fake.trees[hb.collection] = [garage, shed]
    put(hb, "Saw", garage)
    put(hb, "Glue", shelf)
    put(hb, "Spade", shed)
    reads, led = await reads_of(hb), ledger()
    refs = {p["path"][-1]: p["ref"] for p in reads.place_list(led)}
    out = await reads.run(led, Read(tool="place", arg=refs["Garage"]))
    assert sorted(r["name"] for r in out["items"]) == ["Glue", "Saw"] and out["total"] == 2
    sent = [v for k, v in hb.fake.list_queries[-1] if k == "parentIds"]
    assert sorted(sent) == sorted([garage["id"], shelf["id"]])
    # a place holding 60 places is read as 50, one page of 50 rows
    many = [hb.fake.place(f"Bin {i}") for i in range(60)]
    big = hb.fake.place("Big", many)
    hb.fake.trees[hb.collection] = [big]
    reads, led = await reads_of(hb), ledger()
    ref = next(p["ref"] for p in reads.place_list(led) if p["path"] == ["Big"])
    await reads.run(led, Read(tool="place", arg=ref))
    query = hb.fake.list_queries[-1]
    assert len([v for k, v in query if k == "parentIds"]) == PLACE_ROWS
    assert ("pageSize", "50") in query and ("page", "1") in query


async def test_item_read_drops_serial_price_purchase_custom_fields(hb):
    shelf = hb.fake.place("Shelf")
    hb.fake.trees[hb.collection] = [shelf]
    long = "x" * 400
    a = put(hb, "Drill", shelf, manufacturer="Bosch", modelNumber="GSR", serialNumber="SN-99",
            purchasePrice=123.45, purchaseFrom="Shop", description=long, notes="n",
            fields=[{"name": "k", "type": "text", "textValue": "secret"}],
            tags=[{"id": "t1", "name": "tools"}],
            attachments=[{"id": "att", "title": "manual"}])  # fmt: skip
    reads, led = await reads_of(hb, [Tag(id="t1", name="tools")]), ledger()
    await reads.run(led, search("Drill"))
    out = await reads.run(led, Read(tool="item", arg="i1"))
    row = out["item"]
    assert row["maker"] == "Bosch" and row["model"] == "GSR" and row["tags"] == ["tools"]
    assert len(row["description"]) == 200 and row["notes"] == "n" and row["place"] == ["Shelf"]
    dumped = repr(out)
    for banned in (a, "SN-99", "123.45", "Shop", "secret", "att", "manual"):
        assert banned not in dumped
    assert not {"id", "serialNumber", "purchasePrice", "fields", "attachments"} & row.keys()
    assert row_for_ai({"name": "x"}, {}, None).get("tags") is None


async def test_reads_over_12_skipped_with_limit_note(hb):
    put(hb, "Glue")
    reads, led = await reads_of(hb), ledger()
    for _ in range(MAX_READS):
        assert "items" in await reads.run(led, search("glue"))
    hb.fake.list_queries.clear()
    out = await reads.run(led, search("glue"))
    assert out == {"skipped": "limit reached"} and hb.fake.list_queries == []
    assert led.used == MAX_READS


async def test_unknown_ref_read_is_refused_not_run(hb):
    put(hb, "Glue")
    reads, led = await reads_of(hb), ledger()
    hb.fake.calls.clear()
    for read in (Read(tool="item", arg="i9"), Read(tool="place", arg="p9"),
                 Read(tool="item", arg=new_id()), search("x")):  # fmt: skip
        out = await reads.run(led, read)
        assert "refused" in out and "items" not in out
    assert hb.fake.calls == []


async def test_reads_use_only_the_chat_collection_client(hb):
    other = hb.fake.collection(hb.key, "Cabin")
    hb.fake.items[other] = {}
    put(hb, "Glue")
    reads, led = await reads_of(hb), ledger()
    hb.fake.calls.clear()
    await reads.run(led, search("glue"))
    await reads.run(led, Read(tool="item", arg="i1"))
    assert hb.fake.calls and {c[3] for c in hb.fake.calls} == {hb.collection}


READ_ONLY = {"search_items", "item", "places", "items_in", "tags"}
WRITERS = (
    {n for n in dir(HomeboxClient) if not n.startswith("_")} - READ_ONLY
    | {"request", "put", "post", "delete", "patch"}
)  # fmt: skip
NO_IMPORT = (
    "httpx", "aiohttp", "requests", "urllib", "whatsit.saving", "whatsit.undo",
    "whatsit.tidy.save", "whatsit.documents.save", "whatsit.labels", "whatsit.paperless_client",
)  # fmt: skip


def breaks_read_only(source: str) -> list[str]:
    """A guard, not a sandbox: it catches the ways code is likely to write by mistake or by
    copy-paste. It flags imports of anything that can write, importlib, __import__, getattr, and
    any write-method name used as an attribute or called, on any object or alias."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        else:
            mods = []
        if isinstance(node, ast.ImportFrom) and node.module == "whatsit.saving":
            if {a.name for a in node.names} == {"snapshot"}:
                mods = []  # reads only: tells whether an item changed
        found += [
            f"import {m}"
            for m in mods
            if any(m == n or m.startswith(n + ".") for n in NO_IMPORT)
            or m.split(".")[0] == "importlib"
        ]
        if isinstance(node, ast.Attribute) and node.attr in WRITERS:
            found.append(f"use {node.attr}")
        if isinstance(node, ast.Name) and node.id in {"getattr", "__import__", "importlib"}:
            found.append(f"name {node.id}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in WRITERS:
                found.append(f"call {node.func.id}")
    return found


def test_chat_package_can_only_read():
    assert "update_item" in WRITERS and "search_items" not in WRITERS
    files = list((Path(__file__).parents[1] / "src/whatsit/chat").glob("*.py"))
    assert len(files) >= 4
    for path in files:
        assert breaks_read_only(path.read_text()) == [], path.name


def test_read_only_rule_bites():
    assert breaks_read_only("c = self._client\nawait c.update_item(a, b, d)") == ["use update_item"]
    assert breaks_read_only("f = c.update_item") == ["use update_item"]
    assert breaks_read_only("c.update_item") == ["use update_item"]
    assert breaks_read_only("getattr(c, 'update_' + 'item')") == ["name getattr"]
    assert breaks_read_only("__import__('httpx')") == ["name __import__"]
    assert breaks_read_only("import importlib") == ["import importlib"]
    assert breaks_read_only("from importlib import import_module") != []
    assert breaks_read_only("update_item(a, b, c)") == ["call update_item"]
    assert breaks_read_only("import httpx") == ["import httpx"]
    assert breaks_read_only("from whatsit.saving import snapshot") == []
    assert breaks_read_only("from whatsit.saving import snapshot, save_item") != []
    assert breaks_read_only("import whatsit.saving") != []
    assert breaks_read_only("from whatsit.tidy.save import approve") != []
    assert breaks_read_only("await thing.request('PUT', u)") == ["use request"]
    assert breaks_read_only("await client.search_items('x')") == []


async def test_no_tags_sent_when_setting_off(hb):
    hb.fake.tags[hb.collection] = [{"id": "t1", "name": "tools"}]
    put(hb, "Drill", tags=[{"id": "t1", "name": "tools"}])
    off, led = await reads_of(hb, None), ledger()
    assert off.tag_list(led) is None and led.tags == {}
    out = await off.run(led, search("Drill"))
    assert "tags" not in out["items"][0]
    on, led = await reads_of(hb, [Tag(id="t1", name="tools")]), ledger()
    assert on.tag_list(led) == [{"ref": "t1", "name": "tools"}] and led.tags["t1"].id == "t1"


async def test_chats_dropped_after_30_days(hb):
    db, now = hb.app.state.db, utc_now()
    for cid, age in (("old", 31), ("new", 29)):
        await db.execute(
            "INSERT INTO chats (id, user_id, collection_id, title, created_at, touched_at) "
            "VALUES (?, ?, ?, '', ?, ?)",
            (cid, hb.user.id, hb.collection, utcnow(), stamp(now - timedelta(days=age))),
        )
        await db.execute(
            "INSERT INTO chat_messages (id, chat_id, position, role, text, created_at) "
            "VALUES (?, ?, 0, 'person', 'hi', ?)",
            (new_id(), cid, utcnow()),
        )
    await Cleaner(hb.app.state, clock=lambda: now).sweep()
    assert [r["id"] for r in await db.fetchall("SELECT id FROM chats")] == ["new"]
    assert len(await db.fetchall("SELECT * FROM chat_messages")) == 1


async def test_own_chat_404_for_other_person(hb):
    db = hb.app.state.db
    chat = await new_chat(db, hb.user, hb.collection)
    assert (await own_chat(db, hb.user, chat, hb.app.state.memberships))[
        "collection_id"
    ] == hb.collection
    _, bea = await second_person(hb)
    for who, cid in ((bea, chat), (hb.user, "missing")):
        with pytest.raises(ApiError) as e:
            await own_chat(db, who, cid, hb.app.state.memberships)
        assert e.value.status == 404


async def test_second_seed_counts_and_search_leaves_archived_out(hb):
    put(hb, "Glue")
    put(hb, "Glue old", archived=True)
    reads, led = await reads_of(hb), ledger()
    before = hb.fake.reads
    first = await reads.seed(led, "Glue")
    assert [r["name"] for r in first] == ["Glue"] and led.used == 0
    await reads.seed(led, "Glue")
    assert led.used == 1
    out = await reads.run(led, search("Glue"))
    assert [r["name"] for r in out["items"]] == ["Glue"]
    for _ in range(MAX_READS):
        await reads.run(led, search("Glue"))
    assert led.used == MAX_READS
    assert hb.fake.reads - before == 1 + MAX_READS  # seed, second seed ... capped by the counter
    assert await reads.seed(led, "Glue") == []


async def test_deleted_item_read_is_gone_not_an_error(hb):
    item = put(hb, "Glue")
    reads, led = await reads_of(hb), ledger()
    await reads.run(led, search("Glue"))
    del hb.fake.items[hb.collection][item]
    out = await reads.run(led, Read(tool="item", arg="i1"))
    assert out == {"gone": "no longer in Homebox"}


async def test_own_chat_checks_membership(hb):
    db = hb.app.state.db
    chat = await new_chat(db, hb.user, hb.collection)
    await own_chat(db, hb.user, chat, hb.app.state.memberships)
    hb.fake.keys[hb.key] = []
    await age_memberships(hb.app, 99999)
    with pytest.raises(ApiError) as e:
        await own_chat(db, hb.user, chat, hb.app.state.memberships)
    assert e.value.status == 404


async def test_place_read_leaves_archived_out(hb):
    shelf = hb.fake.place("Shelf A")
    hb.fake.trees[hb.collection] = [shelf]
    put(hb, "Glue", shelf)
    put(hb, "Glue old", shelf, archived=True)
    reads, led = await reads_of(hb), ledger()
    ref = next(p["ref"] for p in reads.place_list(led) if p["path"] == ["Shelf A"])
    real = reads._client.items_in

    async def with_archived(ids, q, *, page, size=100):
        # whatever Homebox sends, the read drops archived rows itself
        rows, total = await real(ids, q, page=page, size=size)
        return [*rows, {"id": new_id(), "name": "Glue old", "archived": True}], total + 1

    reads._client.items_in = with_archived
    out = await reads.run(led, Read(tool="place", arg=ref))
    assert [r["name"] for r in out["items"]] == ["Glue"]


async def test_cleanup_chat_delete_nulls_tidy_chat_id(hb):
    db, now = hb.app.state.db, utc_now()
    await db.execute(
        "INSERT INTO chats (id, user_id, collection_id, title, created_at, touched_at) "
        "VALUES ('old', ?, ?, '', ?, ?)",
        (hb.user.id, hb.collection, utcnow(), stamp(now - timedelta(days=31))),
    )
    await db.execute(
        "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, touched_at, "
        "origin, chat_id) VALUES ('t', ?, ?, 0, 0, ?, ?, 'chat', 'old')",
        (hb.user.id, hb.collection, utcnow(), utcnow()),
    )
    await Cleaner(hb.app.state, clock=lambda: now).sweep()
    row = await db.fetchone("SELECT chat_id FROM tidies WHERE id = 't'")
    assert row is not None and row["chat_id"] is None


async def test_item_read_of_an_item_archived_since_is_gone(hb):
    a = put(hb, "Glue")
    reads, led = await reads_of(hb), ledger()
    await reads.run(led, search("Glue"))
    hb.fake.items[hb.collection][a]["archived"] = True
    out = await reads.run(led, Read(tool="item", arg="i1"))
    assert "gone" in out and "item" not in out
