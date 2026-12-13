import ast
import dataclasses
from pathlib import Path

import httpx
from fake_homebox import new_id
from test_routes_documents import ALEX, World, world  # noqa: F401  (the fixture)

from whatsit.documents.save import fill
from whatsit.paperless_client import detail_link

SRC = Path(__file__).parent.parent / "src" / "whatsit"


def approve_body(rev=1, request_id=None):
    return {"revision": rev, "request_id": request_id or "req-" + new_id()}


async def approve(w, rid, **kw):
    return await w.alex_client.post(f"/api/v1/documents/{rid}/approve", json=approve_body(**kw))


def link_url(w, doc_id=1):
    return detail_link(w.app.state.settings.get().paperless_url, doc_id)


async def lines(w, rid):
    return await w.app.state.db.fetchall(
        "SELECT * FROM receipt_lines WHERE receipt_id = ? ORDER BY position", (rid,)
    )


# -- fill ----------------------------------------------------------------------------------------


def test_fill_pure():
    current = {
        "purchaseFrom": "Shop",
        "purchasePrice": 0,
        "warrantyExpires": "0001-01-01T00:00:00Z",
    }
    proposed = {
        "purchase_from": "Acme",
        "purchase_price": "9.5",
        "warranty_expires": "2028-01-05",
        "purchase_date": "2026-01-05",
    }
    assert fill(current, proposed, set()) == {
        "purchasePrice": 9.5,
        "warrantyExpires": "2028-01-05",
        "purchaseDate": "2026-01-05",
    }
    assert fill(current, proposed, {"purchase_from"})["purchaseFrom"] == "Acme"


async def test_fills_only_empty_fields(world):  # noqa: F811
    drill = world.item("Drill", purchaseFrom="Hardware Co", purchasePrice=0)
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 89.5)])
    r = await approve(world, rid)
    assert r.status_code == 200 and r.json()["state"] == "saved"
    item = world.hb.items[world.cid][drill]
    assert item["purchaseFrom"] == "Hardware Co"
    assert item["purchasePrice"] == 89.5
    assert item["purchaseDate"] == "2026-01-05" and item["warrantyExpires"] == "2028-01-05"


async def test_ticked_field_replaced(world):  # noqa: F811
    drill = world.item("Drill", purchaseFrom="Hardware Co")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    r = await world.alex_client.put(
        f"/api/v1/documents/{rid}/lines/{lnid}",
        json={"revision": 1, "item_id": drill, "replace": ["purchase_from"]},
    )
    assert r.status_code == 200
    assert (await approve(world, rid, rev=2)).json()["state"] == "saved"
    assert world.hb.items[world.cid][drill]["purchaseFrom"] == "Acme Ltd"


async def test_field_filled_since_review_is_kept(world):  # noqa: F811
    drill = world.item("Drill")
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    view = (await world.alex_client.get(f"/api/v1/documents/{rid}")).json()
    assert {p["field"]: p["current"] for p in view["lines"][0]["proposals"]}[
        "purchase_from"
    ] is None
    world.hb.items[world.cid][drill]["purchaseFrom"] = "Typed by hand"
    assert (await approve(world, rid)).json()["state"] == "saved"
    assert world.hb.items[world.cid][drill]["purchaseFrom"] == "Typed by hand"


async def test_put_keeps_location_and_everything_else(world):  # noqa: F811
    drill = world.item(
        "Drill", description="18 V", quantity=2, parent={"id": world.place["id"]},
        locationId=world.place["id"], tags=[{"id": "t1", "name": "tools"}], notes="Keep dry",
    )  # fmt: skip
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    (sent,) = world.hb.puts
    assert sent["parentId"] == world.place["id"] and sent["locationId"] == world.place["id"]
    assert sent["name"] == "Drill" and sent["description"] == "18 V" and sent["quantity"] == 2
    assert sent["notes"] == "Keep dry" and sent["tagIds"] == ["t1"]
    assert sent["purchaseFrom"] == "Acme Ltd"


# -- links ---------------------------------------------------------------------------------------


async def test_link_attached_once_even_on_retry(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    world.hb.fail_after_write = True  # the first write is kept but answered 503
    r = await approve(world, rid)
    assert r.status_code == 200 and r.json()["state"] == "saving"
    world.hb.fail_after_write = False
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.status_code == 202 and r.json()["state"] == "saved"
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.status_code == 409
    (link,) = world.hb.links
    assert link == {
        "item": drill, "source_type": "link", "external_id": link_url(world),
        "title": "Drill invoice", "attachment_type": "receipt",
    }  # fmt: skip
    assert len(world.hb.items[world.cid][drill]["attachments"]) == 1


async def test_link_answered_but_not_kept_is_not_marked_done(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    world.hb.drop_next_link = True
    r = await approve(world, rid)
    assert r.status_code == 200 and r.json()["state"] != "saved"
    (line,) = await lines(world, rid)
    assert line["linked_at"] is None and line["problem"]
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.json()["state"] == "saved"
    assert len(world.hb.links) == 2
    assert len(world.hb.items[world.cid][drill]["attachments"]) == 1


async def test_existing_link_not_duplicated(world):  # noqa: F811
    by_path = world.item("A", attachments=[{"path": link_url(world), "title": "x"}])
    rid, _ = await world.receipt(world.alex, lines=[("A", by_path, 1)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    assert world.hb.links == []
    assert all(ln["linked_at"] and ln["filled_at"] for ln in await lines(world, rid))


async def test_same_title_other_document_is_still_linked(world):  # noqa: F811
    other = world.item(
        "B", attachments=[{"path": "https://x.example.com/other", "title": "Drill invoice"}]
    )
    rid, _ = await world.receipt(world.alex, lines=[("B", other, 1)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    assert len(world.hb.links) == 1 and world.hb.links[0]["item"] == other
    assert all(ln["linked_at"] for ln in await lines(world, rid))


def test_lifetime_warranty_counts_as_filled():
    current = {"lifetimeWarranty": True, "warrantyExpires": "0001-01-01T00:00:00Z"}
    proposed = {"warranty_expires": "2028-01-05", "purchase_date": "2026-01-05"}
    assert fill(current, proposed, set()) == {"purchaseDate": "2026-01-05"}
    assert fill(current, proposed, {"warranty_expires"})["warrantyExpires"] == "2028-01-05"


async def test_lifetime_warranty_is_not_overwritten_on_save(world):  # noqa: F811
    drill = world.item("Drill", attachments=[], lifetimeWarranty=True)
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    assert "warrantyExpires" not in world.hb.items[world.cid][drill]


async def test_two_lines_one_item_one_link(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5), ("Drill again", drill, 6)])
    r = await approve(world, rid)
    assert r.json()["state"] == "saved"
    assert [s["lines"] for s in [r.json()]][0][1]["state"] == "saved"
    assert len(world.hb.links) == 1 and len(world.hb.puts) == 1
    assert world.hb.items[world.cid][drill]["purchasePrice"] == 5


async def test_unmatched_lines_ignored(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5), ("Gift wrap", None, 2)])
    r = await approve(world, rid)
    assert r.json()["state"] == "saved"
    assert len(world.hb.puts) == 1 and len(world.hb.links) == 1


async def test_deleted_item_fails_only_its_line(world):  # noqa: F811
    gone, drill = new_id(), world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Gone", gone, 1), ("Drill", drill, 5)])
    r = await approve(world, rid)
    body = r.json()
    assert body["state"] == "failed"
    assert body["problem"] == "Some items couldn't be updated. Try again."
    assert [ln["state"] for ln in body["lines"]] == ["failed", "saved"]
    assert body["lines"][0]["problem"] == "This item is no longer in Homebox."
    assert len(world.hb.links) == 1


async def test_resumes_after_restart_without_duplicates(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    world.hb.lose_answer = True
    r = await approve(world, rid)
    assert r.json()["state"] == "saving"
    world.hb.lose_answer = False
    await world.app.state.documents.drain()  # the checker's round resumes what was saving
    assert (await world.row(rid))["state"] == "saved"
    assert len(world.hb.links) == 1 and len(world.hb.items[world.cid][drill]["attachments"]) == 1


async def test_same_request_id_saves_once(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    first = await approve(world, rid, request_id="req-same-one")
    again = await approve(world, rid, request_id="req-same-one")
    assert first.status_code == again.status_code == 200 and again.json()["state"] == "saved"
    assert len(world.hb.links) == 1 and len(world.hb.puts) == 1
    other = await approve(world, rid, request_id="req-other-one")
    assert other.status_code == 409


async def test_stale_revision_is_refused(world):  # noqa: F811
    drill = world.item("Drill")
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    r = await approve(world, rid, rev=7)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "stale")
    assert world.hb.puts == [] and world.hb.links == []


async def test_no_longer_member_cannot_approve(world):  # noqa: F811
    drill = world.item("Drill")
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    world.hb.keys["alex-key"] = []
    await world.app.state.db.execute("DELETE FROM memberships")
    r = await approve(world, rid)
    assert r.status_code == 404 and (await world.row(rid))["state"] == "ready"
    assert world.hb.puts == [] and world.hb.links == []


async def test_approve_uses_the_approvers_key(world):  # noqa: F811
    drill = world.item("Drill")
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    writes = [c for c in world.hb.calls if c[0] in ("PUT", "POST") and "/entities/" in c[1]]
    assert writes and {c[2] for c in writes} == {"alex-key"}


async def test_nothing_written_without_approve(world):  # noqa: F811
    drill = world.item("Drill")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    c = world.alex_client
    await c.get(f"/api/v1/documents/{rid}")
    await c.put(
        f"/api/v1/documents/{rid}/lines/{lnid}",
        json={"revision": 1, "item_id": drill, "replace": ["purchase_from"]},
    )
    await c.post(f"/api/v1/documents/{rid}/dismiss", json={"revision": 2})
    await world.app.state.documents.drain()
    assert world.hb.puts == [] and world.hb.links == []
    assert not [x for x in world.hb.calls if x[0] in ("PUT", "POST", "DELETE")]


async def test_other_person_gets_404_on_approve(world):  # noqa: F811
    rid, _ = await world.receipt(world.alex, lines=[("Drill", world.item("Drill"), 5)])
    r = await world.sam_client.post(f"/api/v1/documents/{rid}/approve", json=approve_body())
    assert r.status_code == 404 and (await world.row(rid))["state"] == "ready"


async def test_receipt_with_no_matched_line_is_refused(world):  # noqa: F811
    rid, _ = await world.receipt(world.alex, lines=[("Gift wrap", None, 2)])
    r = await approve(world, rid)
    assert r.status_code == 422 and (await world.row(rid))["state"] == "ready"


async def test_unavailable_leaves_saving_and_a_failed_receipt_retries(world):  # noqa: F811
    gone, drill = new_id(), world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Gone", gone, 1), ("Drill", drill, 5)])
    assert (await approve(world, rid)).json()["state"] == "failed"
    world.hb.items[world.cid][gone] = {
        "id": gone,
        "name": "Back",
        "attachments": [],
        "archived": False,
    }
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.status_code == 202 and r.json()["state"] == "saved"
    assert len(world.hb.links) == 2 and len(world.hb.items[world.cid][drill]["attachments"]) == 1


# -- the rules about who writes ------------------------------------------------------------------


def test_only_save_receipt_writes():
    found = {}
    for file in (SRC / "documents").rglob("*.py"):
        tree = ast.parse(file.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("update_item", "attach_link")
                ):
                    found.setdefault((file.name, fn.name), set()).add(node.func.attr)
    assert found == {("save.py", "save_receipt"): {"update_item", "attach_link"}}


# -- one save at a time, and a stuck one says why --------------------------------------------------


async def test_a_save_never_runs_twice_at_once(world):  # noqa: F811
    import asyncio

    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    held, release = asyncio.Event(), asyncio.Event()

    async def hold():
        held.set()
        await release.wait()

    world.hb.after_write = hold  # the first write is kept, then waits
    first = asyncio.create_task(approve(world, rid))
    await asyncio.wait_for(held.wait(), 10)
    world.hb.after_write = None
    await world.app.state.documents.drain()  # the checker's round resumes `saving`
    again = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert again.status_code == 202
    release.set()
    assert (await first).json()["state"] == "saved"
    assert len(world.hb.links) == 1 and len(world.hb.puts) == 1


async def test_a_stuck_save_says_why_and_then_fails(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    answer = world.hb._answer

    def down(request):  # the items are out of reach; the rest answers
        if "/entities/" in request.url.path:
            return httpx.Response(503, text="down")
        return answer(request)

    world.hb.override = down
    r = await approve(world, rid)
    assert r.json()["state"] == "saving" and "trying again" in r.json()["problem"].lower()
    await world.app.state.documents.drain()
    assert (await world.row(rid))["state"] == "saving"
    await world.app.state.documents.drain()
    body = (await world.alex_client.get(f"/api/v1/documents/{rid}")).json()
    assert body["state"] == "failed" and body["problem"] == "Homebox didn't answer. Try again."
    world.hb.override = None
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.json()["state"] == "saved" and r.json()["problem"] is None
    assert len(world.hb.links) == 1


async def test_saving_receipt_keeps_link_after_address_change(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    first = link_url(world)
    world.hb.fail_after_write = True
    assert (await approve(world, rid)).json()["state"] == "saving"
    world.hb.fail_after_write = False
    await world.app.state.settings.update({"paperless_url": "https://moved.example.com"})
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.json()["state"] == "saved"
    assert {link["external_id"] for link in world.hb.links} == {first}
    assert len(world.hb.items[world.cid][drill]["attachments"]) == 1


async def test_the_page_link_follows_the_current_address(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    assert (await approve(world, rid)).json()["state"] == "saved"
    await world.app.state.settings.update({"paperless_url": "https://moved.example.com"})
    r = await world.alex_client.get(f"/api/v1/documents/{rid}")
    assert r.json()["link"] == "https://moved.example.com/documents/1/details"


async def test_approve_without_an_address_stores_no_link(world):  # noqa: F811
    drill = world.item("Drill", attachments=[])
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    settings = world.app.state.settings
    settings._values = dataclasses.replace(settings.get(), paperless_url=None)  # not set
    world.hb.fail_after_write = True
    await approve(world, rid)
    assert (await world.row(rid))["link_url"] is None
