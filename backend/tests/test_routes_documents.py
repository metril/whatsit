import json
from datetime import UTC, datetime, timedelta

import pytest
import respx
from conftest import login_as, new_client, session_cookie, set_oidc_active
from fake_homebox import HB, FakeHomebox, new_id
from fake_paperless import PL, FakePaperless

from whatsit import session
from whatsit.db import utcnow
from whatsit.documents.schema import MatchLine, MatchResult
from whatsit.users import upsert_user

ALEX = "pl-alex-token-1"
SAM = "pl-sam-token-2"


class World:
    def __init__(self, app, alex, sam, cid, hb, paperless, mock, place) -> None:
        self.app, self.hb, self.paperless, self.mock, self.cid = app, hb, paperless, mock, cid
        self.alex_client, self.alex = alex
        self.sam_client, self.sam = sam
        self.place = place

    def item(self, name, **fields) -> str:
        item_id = new_id()
        self.hb.items.setdefault(self.cid, {})[item_id] = {
            "id": item_id, "name": name, "createdAt": "2026-01-02T10:00:00Z", "archived": False,
            "manufacturer": "", "modelNumber": "", "serialNumber": "", **fields,
        }  # fmt: skip
        return item_id

    async def receipt(self, user, *, state="ready", lines=(), doc_id=1, title="Drill invoice"):
        """`lines` are (text, item_id, unit_price)."""
        rid = new_id()
        result = MatchResult(
            kind="receipt", vendor="Acme Ltd", purchase_date=None, warranty_months=24,
            warranty_details=None,
            lines=[
                MatchLine(text=t, quantity=1, unit_price=p, item=None, reason="")
                for t, _, p in lines
            ],
        )  # fmt: skip
        await self.app.state.db.execute(
            "INSERT INTO receipts (id, user_id, collection_id, doc_id, title, created, sender, "
            "state, result, saved_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, '2026-01-05', 'Acme', ?, ?, ?, ?)",
            (rid, user.id, self.cid, doc_id, title, state,
             result.model_dump_json() if lines else None,
             utcnow() if state == "saved" else None, utcnow()),
        )  # fmt: skip
        ids = []
        for n, (text, item_id, price) in enumerate(lines):
            lid = new_id()
            ids.append(lid)
            await self.app.state.db.execute(
                "INSERT INTO receipt_lines (id, receipt_id, position, text, quantity, unit_price, "
                "item_id, item_name) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (lid, rid, n, text, price, item_id, "Named" if item_id else None),
            )
        return rid, ids

    async def row(self, rid):
        return await self.app.state.db.fetchone("SELECT * FROM receipts WHERE id = ?", (rid,))


@pytest.fixture
async def world(make_client):
    app, c = await make_client()
    await app.state.settings.update({"homebox_url": HB, "paperless_url": PL})
    await set_oidc_active(app)
    alex = await login_as(c, admin=False)
    sam = await upsert_user(
        app.state.db, app.state.settings.get().oidc_issuer, "s", "sam", None, False
    )
    c2 = new_client(app)
    c2.cookies.set(session.COOKIE, session_cookie(app, sam.id))
    with respx.mock(assert_all_called=False) as mock:
        hb = FakeHomebox(mock)
        paperless = FakePaperless(mock)
        paperless.user(ALEX, "alex")
        paperless.user(SAM, "sam")
        shed = hb.place("Shed")
        cid = hb.collection("alex-key", "Home", tree=[shed])
        hb.keys["sam-key"] = [{"id": cid, "name": "Home"}]
        for client, key, token in ((c, "alex-key", ALEX), (c2, "sam-key", SAM)):
            assert (await client.put("/api/v1/me/connections/homebox", json={"token": key})).json()[
                "ok"
            ]
            assert (
                await client.put("/api/v1/me/connections/paperless", json={"token": token})
            ).json()["ok"]
        yield World(app, (c, alex), (c2, sam), cid, hb, paperless, mock, shed)
    await c2.aclose()


def put_body(rev, item_id, replace=()):
    return {"revision": rev, "item_id": item_id, "replace": list(replace)}


async def test_list_shows_only_own_receipts(world):
    mine, _ = await world.receipt(world.alex, doc_id=1, lines=[("Drill", world.item("Bosch"), 5)])
    await world.receipt(world.sam, doc_id=2)
    await world.receipt(world.alex, doc_id=3, state="nothing")
    await world.receipt(world.alex, doc_id=4, state="dismissed")
    old, _ = await world.receipt(world.alex, doc_id=5, state="saved")
    await world.app.state.db.execute(
        "UPDATE receipts SET saved_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(days=40)).isoformat(), old),
    )
    r = await world.alex_client.get("/api/v1/documents")
    assert r.status_code == 200
    body = r.json()
    assert [x["id"] for x in body["receipts"]] == [mine]
    assert body["receipts"][0]["matched"] == 1 and body["receipts"][0]["total"] == 1
    assert body["checking"] is False and body["problem"] is None
    assert body["receipts"][0]["link"] == f"{PL}/documents/1/details"
    theirs = (await world.sam_client.get("/api/v1/documents")).json()["receipts"]
    assert [x["doc_id"] for x in theirs] == [2]


async def test_other_person_gets_404_on_every_document_route(world):
    item = world.item("Bosch drill")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Drill", item, 5)])
    made_up = new_id()
    calls = [
        ("GET", "", {}),
        ("GET", "/thumb", {}),
        ("GET", "/items", {"params": {"q": "x"}}),
        ("PUT", f"/lines/{lnid}", {"json": put_body(1, None)}),
        ("POST", "/dismiss", {"json": {"revision": 1}}),
        ("POST", "/retry", {}),
    ]
    for method, tail, kw in calls:
        theirs = await world.sam_client.request(method, f"/api/v1/documents/{rid}{tail}", **kw)
        none = await world.sam_client.request(
            method, f"/api/v1/documents/{made_up}{tail.replace(lnid, made_up)}", **kw
        )
        assert theirs.status_code == 404, (method, tail)
        assert (theirs.status_code, theirs.json()) == (none.status_code, none.json()), (
            method,
            tail,
        )
    assert (await world.row(rid))["state"] == "ready" and (await world.row(rid))["revision"] == 1
    nothing, _ = await world.receipt(world.alex, state="nothing", doc_id=9)
    assert (await world.alex_client.get(f"/api/v1/documents/{nothing}")).status_code == 404


async def test_view_shows_lifetime_warranty_as_filled(world):
    drill = world.item("Drill", lifetimeWarranty=True, warrantyExpires="0001-01-01T00:00:00Z")
    rid, _ = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    line = (await world.alex_client.get(f"/api/v1/documents/{rid}")).json()["lines"][0]
    current = {p["field"]: p["current"] for p in line["proposals"]}
    assert current["warranty_expires"] is not None


async def test_view_reads_current_values(world):
    drill = world.item(
        "Bosch drill",
        purchaseFrom="Hardware Co",
        purchasePrice=0,
        warrantyExpires="0001-01-01T00:00:00Z",
        purchaseDate="2025-03-04T00:00:00Z",
    )
    rid, (first, second) = await world.receipt(
        world.alex, lines=[("Drill", drill, 89.5), ("Gift wrap", None, 2)]
    )
    r = await world.alex_client.get(f"/api/v1/documents/{rid}")
    assert r.status_code == 200
    lines = r.json()["lines"]
    got = {p["field"]: (p["value"], p["current"], p["replace"]) for p in lines[0]["proposals"]}
    assert got["purchase_from"] == ("Acme Ltd", "Hardware Co", False)
    assert got["purchase_date"] == ("2026-01-05", "2025-03-04", False)
    assert got["purchase_price"] == ("89.5", None, False)
    assert got["warranty_expires"] == ("2028-01-05", None, False)
    assert lines[0]["item"] == {"id": drill, "name": "Named"}
    assert lines[1]["proposals"] == [] and lines[1]["item"] is None
    assert lines[0]["state"] == "waiting" and lines[0]["shared"] is False
    world.hb.items[world.cid][drill]["purchaseFrom"] = "Changed"
    again = (await world.alex_client.get(f"/api/v1/documents/{rid}")).json()["lines"][0]
    assert {p["field"]: p["current"] for p in again["proposals"]}["purchase_from"] == "Changed"


async def test_thumb_uses_owners_token(world):
    world.paperless.doc(7, utcnow(), owner=None)
    rid, _ = await world.receipt(world.alex, doc_id=7)
    r = await world.alex_client.get(f"/api/v1/documents/{rid}/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.content == world.paperless.thumb_body
    assert "private" in r.headers["cache-control"]
    asked = [q for q in world.paperless.requests if q.url.path.endswith("/documents/7/thumb/")]
    assert [q.headers["authorization"] for q in asked] == [f"Token {ALEX}"]
    assert all(q.url.host == "paperless.example.com" for q in asked)
    world.paperless.thumb_type = "text/html"
    bad = await world.alex_client.get(f"/api/v1/documents/{rid}/thumb")
    assert bad.status_code == 503 and "html" not in bad.text
    await world.app.state.db.execute(
        "UPDATE users SET paperless_token = NULL WHERE id = ?", (world.alex.id,)
    )
    gone = await world.alex_client.get(f"/api/v1/documents/{rid}/thumb")
    assert (gone.status_code, gone.json()["error"]["code"]) == (409, "not_connected")


async def test_change_line_item_and_clear(world):
    drill, saw = world.item("Bosch drill"), world.item("Hand saw")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Tool", None, 5)])
    url = f"/api/v1/documents/{rid}/lines/{lnid}"
    r = await world.alex_client.put(url, json=put_body(1, drill, ["purchase_from"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 2 and body["lines"][0]["item"] == {
        "id": drill,
        "name": "Bosch drill",
    }
    assert [p["field"] for p in body["lines"][0]["proposals"] if p["replace"]] == ["purchase_from"]
    r = await world.alex_client.put(url, json=put_body(2, saw))
    assert r.json()["lines"][0]["item"]["name"] == "Hand saw" and r.json()["revision"] == 3
    assert not any(p["replace"] for p in r.json()["lines"][0]["proposals"])
    r = await world.alex_client.put(url, json=put_body(3, None))
    assert r.json()["lines"][0]["item"] is None and r.json()["revision"] == 4
    assert r.json()["lines"][0]["proposals"] == []
    assert not [c for c in world.mock.calls if c.request.method in ("PUT", "POST")
                and c.request.url.host == "homebox.example.com"][2:]  # fmt: skip


async def test_change_to_place_or_other_collection_refused(world):
    other = world.hb.collection("alex-key", "Garage")
    stranger = new_id()
    world.hb.items.setdefault(other, {})[stranger] = {
        "id": stranger,
        "name": "Elsewhere",
        "createdAt": "x",
    }
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Tool", None, 5)])
    url = f"/api/v1/documents/{rid}/lines/{lnid}"
    for bad in (world.place["id"], stranger, new_id()):
        r = await world.alex_client.put(url, json=put_body(1, bad))
        assert r.status_code == 422 and r.json()["error"]["code"] == "not_an_item", bad
    assert (await world.row(rid))["revision"] == 1
    assert (await world.alex_client.put(url, json=put_body(1, "../x"))).status_code in (404, 422)


async def test_stale_revision_409(world):
    drill = world.item("Bosch drill")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Tool", None, 5)])
    url = f"/api/v1/documents/{rid}/lines/{lnid}"
    assert (await world.alex_client.put(url, json=put_body(1, drill))).status_code == 200
    r = await world.alex_client.put(url, json=put_body(1, None))
    assert (r.status_code, r.json()["error"]["code"]) == (409, "stale")
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/dismiss", json={"revision": 1})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "stale")
    busy, (ln2,) = await world.receipt(world.alex, state="saving", doc_id=2, lines=[("T", None, 1)])
    r = await world.alex_client.put(
        f"/api/v1/documents/{busy}/lines/{ln2}", json=put_body(1, drill)
    )
    assert r.status_code == 409


async def test_dismiss_hides_receipt(world):
    rid, _ = await world.receipt(world.alex, lines=[("Tool", None, 5)])
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/dismiss", json={"revision": 1})
    assert r.status_code == 200 and r.json()["state"] == "dismissed" and r.json()["revision"] == 2
    assert (await world.alex_client.get("/api/v1/documents")).json()["receipts"] == []
    saved, _ = await world.receipt(world.alex, state="saved", doc_id=3)
    r = await world.alex_client.post(f"/api/v1/documents/{saved}/dismiss", json={"revision": 1})
    assert r.status_code == 409 and (await world.row(saved))["state"] == "saved"


async def test_retry_requeues_a_failed_match(world):
    rid, _ = await world.receipt(world.alex, state="failed")
    await world.app.state.db.execute(
        "UPDATE receipts SET attempts = 3, problem = 'no' WHERE id = ?", (rid,)
    )
    r = await world.alex_client.post(f"/api/v1/documents/{rid}/retry")
    assert r.status_code == 202 and r.json()["state"] == "queued"
    row = await world.row(rid)
    assert (row["state"], row["attempts"], row["problem"]) == ("queued", 0, None)
    ready, _ = await world.receipt(world.alex, doc_id=2)
    assert (await world.alex_client.post(f"/api/v1/documents/{ready}/retry")).status_code == 409


async def test_two_lines_one_item_marked_shared(world):
    drill = world.item("Bosch drill")
    rid, _ = await world.receipt(
        world.alex, lines=[("Drill", drill, 5), ("Bit set", None, 1), ("Drill again", drill, 5)]
    )
    lines = (await world.alex_client.get(f"/api/v1/documents/{rid}")).json()["lines"]
    assert [ln["shared"] for ln in lines] == [False, False, True]


async def test_item_search_for_the_picker(world):
    world.item("Bosch drill")
    world.item("Hand saw")
    rid, _ = await world.receipt(world.alex)
    r = await world.alex_client.get(f"/api/v1/documents/{rid}/items", params={"q": "drill"})
    assert r.status_code == 200 and [h["name"] for h in r.json()] == ["Bosch drill"]
    assert (await world.alex_client.get(f"/api/v1/documents/{rid}/items")).status_code == 422


async def test_no_token_in_any_document_response(world):
    drill = world.item("Bosch drill")
    rid, (lnid,) = await world.receipt(world.alex, lines=[("Drill", drill, 5)])
    alex, sam, base = world.alex_client, world.sam_client, f"/api/v1/documents/{rid}"
    texts = [
        (await alex.get("/api/v1/documents")).text,
        (await alex.get(base)).text,
        (await alex.get(f"{base}/items?q=d")).text,
        (await alex.put(f"{base}/lines/{lnid}", json=put_body(1, drill))).text,
        (await sam.get(base)).text,
        (await alex.post(f"{base}/dismiss", json={"revision": 2})).text,
    ]
    for text in texts:
        for secret in (ALEX, SAM, "alex-key", "sam-key", "paperless_token"):
            assert secret not in text
    assert json.loads(texts[1])["lines"]
