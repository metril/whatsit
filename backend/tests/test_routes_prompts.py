import logging

import pytest
from conftest import login_as, new_client
from fake_homebox import new_id
from test_sessions import walk

from whatsit.compose import FENCE
from whatsit.recognise import SENDS
from whatsit.schemas import PromptVersionOut

BASE = "/api/v1/settings/prompts"
NAMES = ["recognise", "correct", "label", "match", "find_look", "find_rank", "tidy", "chat"]


@pytest.fixture
async def admin(make_client):
    app, c = await make_client()
    await login_as(c, admin=True)
    return app, c


def code(r):
    return r.status_code, r.json()["error"]["code"]


async def test_every_prompt_route_requires_admin(make_client):
    app, c = await make_client()
    found = sorted(
        (m, path.replace("{name}", "chat").replace("{vid}", "1"))
        for methods, path in walk(app.routes)
        if path.startswith(BASE)
        for m in methods - {"HEAD", "OPTIONS"}
    )
    assert len(found) >= 6
    for method, path in found:
        assert (await c.request(method, path, json={"version": 0})).status_code == 401, path
    await login_as(c, admin=False)
    for method, path in found:
        r = await c.request(method, path, json={"version": 0, "text": "x"})
        assert code(r) == (403, "admin_required"), path


async def test_list_has_eight_with_fixed_text(admin):
    _, c = admin
    body = (await c.get(BASE)).json()
    assert [p["name"] for p in body] == NAMES
    for p in body:
        assert p["fixed"].strip() and p["text"] == p["default_text"]
        assert (p["edited"], p["version"]) == (False, 0)


async def test_put_blank_422_prompt_blank(admin):
    _, c = admin
    r = await c.put(f"{BASE}/chat", json={"text": " \n\t ", "version": 0})
    assert code(r) == (422, "prompt_blank")


async def test_put_4001_422(admin):
    _, c = admin
    r = await c.put(f"{BASE}/chat", json={"text": "x" * 4001, "version": 0})
    assert r.status_code == 422
    r = await c.put(f"{BASE}/chat", json={"text": "x" * 4000, "version": 0})
    assert r.status_code == 200


async def test_stale_version_refused(admin):
    _, c = admin
    assert (await c.put(f"{BASE}/chat", json={"text": "one", "version": 0})).status_code == 200
    r = await c.put(f"{BASE}/chat", json={"text": "two", "version": 0})
    assert code(r) == (409, "prompt_changed")
    for path in ("reset", "keep", "restore/1"):
        r = await c.post(f"{BASE}/chat/{path}", json={"version": 0})
        assert code(r) == (409, "prompt_changed"), path
    assert (await c.get(BASE)).json()[-1]["text"] == "one"


async def test_reset_restore_keep_round_trip(admin):
    _, c = admin
    v1 = (await c.put(f"{BASE}/chat", json={"text": "one", "version": 0})).json()
    assert (v1["edited"], v1["version"]) == (True, 1)
    v2 = (await c.put(f"{BASE}/chat", json={"text": "two", "version": 1})).json()
    hist = (await c.get(f"{BASE}/chat/history")).json()
    assert [h["text"] for h in hist] == ["two", "one"]
    reset = (await c.post(f"{BASE}/chat/reset", json={"version": v2["version"]})).json()
    assert (reset["edited"], reset["text"] == reset["default_text"]) == (False, True)
    back = (
        await c.post(f"{BASE}/chat/restore/{hist[1]['id']}", json={"version": reset["version"]})
    ).json()
    assert (back["text"], back["edited"]) == ("one", True)
    assert (await c.get(f"{BASE}/chat/history")).json()[0]["note"] == "restored"
    kept = (await c.post(f"{BASE}/chat/keep", json={"version": back["version"]})).json()
    assert kept["text"] == "one" and kept["version"] == back["version"] + 1
    assert len((await c.get(f"{BASE}/chat/history")).json()) == 5


async def test_restore_other_tasks_version_404(admin):
    _, c = admin
    await c.put(f"{BASE}/chat", json={"text": "one", "version": 0})
    vid = (await c.get(f"{BASE}/chat/history")).json()[0]["id"]
    r = await c.post(f"{BASE}/tidy/restore/{vid}", json={"version": 0})
    assert code(r) == (404, "prompt_version")


async def test_unknown_name_404(admin):
    _, c = admin
    for method, path, body in (
        ("PUT", f"{BASE}/nope", {"text": "x", "version": 0}),
        ("POST", f"{BASE}/nope/reset", {"version": 0}),
        ("POST", f"{BASE}/nope/restore/1", {"version": 0}),
        ("POST", f"{BASE}/nope/keep", {"version": 0}),
        ("GET", f"{BASE}/nope/history", None),
    ):
        r = await c.request(method, path, json=body)
        assert r.status_code == 404, path
        assert r.json()["error"]["code"]


async def test_prompt_text_never_logged(admin, caplog):
    _, c = admin
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="aiosqlite")  # the driver echoes its own SQL
    secret = "zebra-mango-9137"
    await c.put(f"{BASE}/chat", json={"text": secret, "version": 0})
    await c.put(f"{BASE}/chat", json={"text": secret, "version": 0})  # stale
    await c.put(f"{BASE}/chat", json={"text": "x" * 4001 + secret, "version": 1})
    await c.get(f"{BASE}/chat/history")
    assert secret not in caplog.text


async def test_sends_mentions_admin_changes():
    line = [s for s in SENDS if "instructions" in s]
    assert line and "admin" in line[0] and "changes" in line[0] and "field rules" in line[0]


async def test_saved_text_is_cleaned_and_member_name_not_leaked(admin):
    _, c = admin
    r = await c.put(f"{BASE}/chat", json={"text": "a​b", "version": 0})
    assert r.json()["text"] == "ab"
    hist = (await c.get(f"{BASE}/chat/history")).json()
    assert set(hist[0]) == {"id", "text", "note", "saved_by", "saved_at"}
    assert (hist[0]["saved_by"], hist[0]["note"]) == ("test-admin", "edited")


@pytest.mark.parametrize(
    "disguise",
    [
        lambda s: s.replace("e", "ｅ").replace("a", "ａ"),  # fullwidth letters
        lambda s: s.replace("'", "’"),  # curly apostrophe
        lambda s: "".join(ch + "́" if ch == "e" else ch for ch in s),  # combining marks
        lambda s: s.replace(" ", "  "),
        lambda s: s.replace(",", "").replace(";", ""),
    ],
    ids=["fullwidth", "curly", "combining", "spaces", "punctuation"],
)
async def test_fence_disguises_refused(admin, disguise):
    _, c = admin
    r = await c.put(f"{BASE}/chat", json={"text": "Hi. " + disguise(FENCE), "version": 0})
    assert code(r) == (422, "prompt_fence")
    r = await c.put(
        "/api/v1/settings",
        json={"field_rules": {"fields": {"name": disguise(FENCE)}, "custom": []}},
    )
    assert r.status_code == 422


async def test_restore_checks_the_old_text_too(admin):
    app, c = admin
    await c.put(f"{BASE}/chat", json={"text": "fine", "version": 0})
    for bad in (FENCE, "x" * 4001):
        await app.state.db.execute(
            "INSERT INTO prompt_versions (name, text, based_on, user_id, created_at, note) "
            "VALUES ('chat', ?, 'h', 1, '2026-01-01T00:00:00Z', 'edited')",
            (bad,),
        )
        vid = (await app.state.db.fetchone("SELECT max(id) AS i FROM prompt_versions"))["i"]
        store = app.state.ai.prompts
        store._history["chat"].insert(
            0, PromptVersionOut(id=vid, text=bad, note="edited", saved_by=None, saved_at="x")
        )
        r = await c.post(f"{BASE}/chat/restore/{vid}", json={"version": 1})
        assert r.status_code == 422, bad[:10]
    assert (await c.get(BASE)).json()[-1]["text"] == "fine"


async def test_reset_and_keep_show_in_history(admin):
    _, c = admin
    v = (await c.put(f"{BASE}/chat", json={"text": "one", "version": 0})).json()
    v = (await c.post(f"{BASE}/chat/reset", json={"version": v["version"]})).json()
    hist = (await c.get(f"{BASE}/chat/history")).json()
    assert [(h["note"], h["text"]) for h in hist] == [
        ("reset", v["default_text"]),
        ("edited", "one"),
    ]
    back = (
        await c.post(f"{BASE}/chat/restore/{hist[1]['id']}", json={"version": v["version"]})
    ).json()
    assert back["text"] == "one"
    kept = (await c.post(f"{BASE}/chat/keep", json={"version": back["version"]})).json()
    hist = (await c.get(f"{BASE}/chat/history")).json()
    assert [h["note"] for h in hist] == ["kept", "restored", "reset", "edited"]
    assert hist[0]["text"] == kept["text"] == "one"


async def admin_with_items(hb):
    """An admin of their own, in a collection with one item in it."""
    client = new_client(hb.app)
    await login_as(client, admin=True)
    key = "bea-key-0002"
    hb.fake.keys.setdefault(key, [])
    cid = hb.fake.collection(key, "Elsewhere")
    assert (await client.put("/api/v1/me/connections/homebox", json={"token": key})).json()["ok"]
    item_id = new_id()
    hb.fake.items.setdefault(cid, {})[item_id] = {
        "id": item_id, "name": "Claw hammer", "archived": False,
        "createdAt": "2026-01-01T00:00:01Z", "parent": {"id": new_id(), "name": "Shed"},
    }  # fmt: skip
    return client, cid, item_id


async def test_item_search_only_in_the_admins_collections(hb):
    client, cid, item_id = await admin_with_items(hb)
    r = await client.get(f"{BASE}/items", params={"collection_id": cid, "q": "hammer"})
    assert r.status_code == 200, r.text
    (hit,) = r.json()
    assert (hit["id"], hit["name"], hit["place"]) == (item_id, "Claw hammer", "Shed")
    r = await client.get(f"{BASE}/items", params={"collection_id": hb.collection, "q": "x"})
    assert r.status_code == 404  # someone else's collection
    r = await client.get(f"{BASE}/items", params={"collection_id": "nope", "q": "x"})
    assert r.status_code == 404
    assert (
        await hb.client.get(f"{BASE}/items", params={"collection_id": cid, "q": "x"})
    ).status_code == 403
    await client.aclose()


async def test_item_search_only_reads(hb):
    client, cid, _ = await admin_with_items(hb)
    hb.fake.calls.clear()
    await client.get(f"{BASE}/items", params={"collection_id": cid, "q": "hammer"})
    assert hb.fake.calls and all(c[0] == "GET" for c in hb.fake.calls)
    await client.aclose()
