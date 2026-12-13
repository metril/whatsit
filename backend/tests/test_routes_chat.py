"""Chat through the app: private to its owner, one question at a time, nothing stored on a stop."""

import asyncio
import json
import logging

import pytest
from conftest import age_memberships
from fake_ai import SECRET, FindFake, chat_change, chat_proposal, chat_read, chat_reply
from fake_homebox import new_id
from jobs_kit import HANG
from shoot import second_person
from test_chat_reads import put

from whatsit.ai.types import AiError
from whatsit.db import utcnow

STRANGER = "00000000-0000-0000-0000-00000000cccc"


def chats(cid) -> str:
    return f"/api/v1/collections/{cid}/chats"


def say(chat_id) -> str:
    return f"/api/v1/chats/{chat_id}/messages"


def looks(*replies):
    """The AI first looks up the drill, then gives these replies."""
    return [chat_reply(answer=False, reads=[chat_read("search", "Drill")]), *replies]


def body(text="where is the drill", request_id=None) -> dict:
    return {"text": text, "request_id": request_id or new_id()}


async def ready(hb, provider=None, **settings):
    provider = provider or FindFake()
    hb.app.state.ai._provider_for = lambda values: provider
    await hb.app.state.settings.update({"ai_provider": "anthropic", **settings})
    return provider


async def start(client, cid) -> str:
    r = await client.post(chats(cid))
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def rows(hb, table):
    return await hb.app.state.db.fetchall(f"SELECT * FROM {table}")  # noqa: S608


async def test_create_list_get_delete_own_only(hb):
    await ready(hb, FindFake(chat=[chat_reply("It is on the shelf.")]))
    bea, _ = await second_person(hb)
    chat_id = await start(hb.client, hb.collection)
    made = (await hb.client.get(f"/api/v1/chats/{chat_id}")).json()
    assert made["collection_id"] == hb.collection and made["messages"] == []
    sent = await hb.client.post(say(chat_id), json=body("where is the drill"))
    assert sent.status_code == 200, sent.text
    reply = sent.json()
    assert reply["role"] == "whatsit" and reply["text"] == "It is on the shelf."
    got = (await hb.client.get(f"/api/v1/chats/{chat_id}")).json()
    assert [m["role"] for m in got["messages"]] == ["person", "whatsit"]
    assert got["messages"][0]["parts"] == [{"text": "where is the drill", "item": None}]
    listed = (await hb.client.get(chats(hb.collection))).json()
    assert [(c["id"], c["count"], c["title"]) for c in listed] == [
        (chat_id, 2, "where is the drill")
    ]
    assert (await bea.get(chats(hb.collection))).json() == []
    assert (await bea.get(f"/api/v1/chats/{chat_id}")).status_code == 404
    assert (await bea.delete(f"/api/v1/chats/{chat_id}")).status_code == 404
    assert (await hb.client.delete(f"/api/v1/chats/{chat_id}")).status_code == 204
    assert (await hb.client.get(f"/api/v1/chats/{chat_id}")).status_code == 404
    assert (await hb.client.get(chats(hb.collection))).json() == []
    assert await rows(hb, "chat_messages") == []


async def test_other_person_gets_404_on_every_chat_route(hb):
    provider = await ready(
        hb,
        FindFake(
            chat=looks(chat_reply("Tidied.", proposal=chat_proposal(chat_change("i1", name="X"))))
        ),
    )
    drill = put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    r = await hb.client.post(say(chat_id), json=body("rename the drill"))
    tidy = r.json()["proposal"]
    assert tidy is not None, r.text
    tid, iid = tidy["tidy_id"], tidy["items"][0]["id"]
    bea, _ = await second_person(hb)  # an admin in the same collection
    sent = len(provider.sent)
    made_up = new_id()
    routes = [
        ("GET", "/api/v1/chats/{c}", None),
        ("DELETE", "/api/v1/chats/{c}", None),
        ("POST", "/api/v1/chats/{c}/messages", body()),
        ("GET", "/api/v1/tidies/{t}", None),
        ("GET", "/api/v1/tidies/{t}/items/{i}", None),
        ("POST", "/api/v1/tidies/{t}/approve-sure", None),
        ("POST", "/api/v1/tidies/{t}/items/{i}/dismiss", {"revision": 1}),
        ("POST", "/api/v1/tidies/{t}/items/{i}/again", {"revision": 1}),
    ]
    for method, path, payload in routes:
        answers = []
        for ids in ({"c": chat_id, "t": tid, "i": iid}, {"c": made_up, "t": made_up, "i": made_up}):
            r = await bea.request(method, path.format(**ids), json=payload)
            answers.append((r.status_code, r.json()))
        assert answers[0] == answers[1] and answers[0][0] == 404, (method, path, answers)
    assert len(provider.sent) == sent and drill
    assert (await hb.client.get(f"/api/v1/chats/{chat_id}")).status_code == 200


async def test_removed_member_cannot_send(hb):
    provider = await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    hb.fake.keys[hb.key] = []
    await age_memberships(hb.app, 99999)
    for method, path, payload in (
        ("POST", say(chat_id), body()),
        ("GET", f"/api/v1/chats/{chat_id}", None),
        ("DELETE", f"/api/v1/chats/{chat_id}", None),
    ):
        r = await hb.client.request(method, path, json=payload)
        assert r.status_code == 404, (method, r.text)
    assert provider.sent == []


async def test_lasting_pause_409_before_any_call(hb):
    provider = await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    jobs = hb.app.state.jobs
    jobs._close("bad_key", None, jobs._fp())
    r = await hb.client.post(say(chat_id), json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert r.json()["error"]["message"] == jobs.gate().message
    assert provider.sent == [] and await rows(hb, "chat_messages") == []


async def test_ai_off_409_names_the_reason(hb):
    chat_id = await start(hb.client, hb.collection)
    hb.app.state.ai._provider_for = lambda values: None
    r = await hb.client.post(say(chat_id), json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert "AI isn't set up" in r.json()["error"]["message"]
    assert await rows(hb, "chat_messages") == []


async def test_paused_midway_stores_nothing(hb):
    provider = await ready(hb, monthly_limit_usd=0.000001)
    put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    r = await hb.client.post(say(chat_id), json=body("where is the drill"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert "limit" in r.json()["error"]["message"]
    assert await rows(hb, "chat_messages") == [] and await rows(hb, "tidies") == []
    assert not hb.app.state.chatting and provider.sent == []


async def test_one_message_at_a_time(hb):
    provider = await ready(hb, FindFake(chat=[HANG]))
    bea, _ = await second_person(hb)
    chat_id = await start(hb.client, hb.collection)
    other = await start(hb.client, hb.collection)
    first = asyncio.create_task(hb.client.post(say(chat_id), json=body()))
    await provider.until(1)
    r = await hb.client.post(say(other), json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "chatting"
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    async with asyncio.timeout(5):
        while hb.app.state.chatting:
            await asyncio.sleep(0.01)
    assert bea  # another person is not held up by this one
    states = [u["state"] for u in await rows(hb, "ai_usage")]
    assert "reserved" not in states


async def test_slow_message_504_leaves_no_reservation(hb, monkeypatch):
    import whatsit.routes_chat as routes

    monkeypatch.setattr(routes, "CHAT_SECONDS", 0.2)
    await ready(hb, FindFake(chat=[HANG]))
    chat_id = await start(hb.client, hb.collection)
    async with asyncio.timeout(10):
        r = await hb.client.post(say(chat_id), json=body())
    assert r.status_code == 504 and r.json()["error"]["code"] == "chat_slow"
    assert not hb.app.state.chatting
    states = [u["state"] for u in await rows(hb, "ai_usage")]
    assert "reserved" not in states
    assert await rows(hb, "chat_messages") == []


async def test_same_request_id_answers_once(hb):
    provider = await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    one = await hb.client.post(say(chat_id), json=body("where is it", "same-1"))
    calls = len(provider.sent)
    two = await hb.client.post(say(chat_id), json=body("where is it", "same-1"))
    assert one.status_code == two.status_code == 200
    assert one.json() == two.json() and len(provider.sent) == calls
    assert len(await rows(hb, "chat_messages")) == 2


async def test_chat_full_after_50(hb):
    provider = await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    for n in range(50):
        await hb.app.state.db.execute(
            "INSERT INTO chat_messages (id, chat_id, position, role, text, created_at) "
            "VALUES (?, ?, ?, 'person', 'x', ?)",
            (new_id(), chat_id, n, utcnow()),
        )
    r = await hb.client.post(say(chat_id), json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "chat_full"
    assert provider.sent == []


async def test_text_over_500_422(hb):
    provider = await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    for text in ("x" * 501, ""):
        r = await hb.client.post(say(chat_id), json=body(text))
        assert r.status_code == 422 and "error" in r.json()
    assert (await hb.client.post(say(chat_id), json=body("x" * 500))).status_code == 200
    assert len(provider.sent) == 1


async def test_delete_dismisses_open_proposal_items(hb):
    await ready(
        hb,
        FindFake(
            chat=[
                chat_reply(answer=False, reads=[chat_read("search", "Drill")]),
                chat_reply(answer=False, reads=[chat_read("search", "Saw")]),
                chat_reply(
                    "Done.",
                    proposal=chat_proposal(
                        chat_change("i1", name="Cordless drill"), chat_change("i2", name="Saw 2")
                    ),
                ),
            ]
        ),
    )
    put(hb, "Drill"), put(hb, "Saw")
    chat_id = await start(hb.client, hb.collection)
    r = await hb.client.post(say(chat_id), json=body("rename the drill and the saw"))
    proposal = r.json()["proposal"]
    assert proposal and len(proposal["items"]) == 2, r.text
    tid = proposal["tidy_id"]
    first, second = (i["id"] for i in proposal["items"])
    await hb.app.state.db.execute(
        "UPDATE tidy_items SET state = 'saved' WHERE id = ?", (first,)
    )  # approved earlier
    assert (await hb.client.delete(f"/api/v1/chats/{chat_id}")).status_code == 204
    tidy = (await hb.client.get(f"/api/v1/tidies/{tid}")).json()
    states = {i["id"]: i["state"] for i in tidy["items"]}
    assert states == {first: "saved", second: "dismissed"}
    assert tidy["chat_id"] is None and tidy["origin"] == "chat"
    assert len(await rows(hb, "tidies")) == 1


async def test_skipped_items_noted_when_all_skipped(hb):
    await ready(
        hb,
        FindFake(
            chat=[
                *(
                    looks(chat_reply("Ok.", proposal=chat_proposal(chat_change("i1", name="D 2"))))
                    * 2
                )
            ]
        ),
    )
    put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    first = await hb.client.post(say(chat_id), json=body("rename the drill"))
    assert first.json()["proposal"]["skipped"] == []
    second = await hb.client.post(say(chat_id), json=body("rename the drill again"))
    assert second.status_code == 200, second.text
    reply = second.json()
    assert reply["proposal"] is None
    assert "Drill" in reply["text"] and "another tidy" in reply["text"]
    got = (await hb.client.get(f"/api/v1/chats/{chat_id}")).json()
    assert got["messages"][-1]["text"] == reply["text"]


async def test_not_found_names_the_collection(hb):
    await ready(hb, FindFake(chat=[chat_reply(text="  ")]))
    chat_id = await start(hb.client, hb.collection)
    r = await hb.client.post(say(chat_id), json=body("where is the unicorn"))
    assert r.json()["text"] == "I couldn't find that in Home."


async def test_no_key_or_message_text_in_logs_or_errors(hb, caplog):
    caplog.set_level(logging.DEBUG)
    await ready(hb, FindFake(chat=[AiError("rejected", message=SECRET), chat_reply()]))
    chat_id = await start(hb.client, hb.collection)
    question = "zebra-crossing-question about my passport"
    bad = await hb.client.post(say(chat_id), json=body(question))
    assert bad.status_code == 502 and bad.json()["error"]["code"] == "ai_failed"
    good = await hb.client.post(say(chat_id), json=body(question))
    assert good.status_code == 200
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("whatsit"))
    for text in (bad.text, good.text, caplog.text, ours):
        assert SECRET not in text
    for text in (bad.text, ours):
        assert "zebra-crossing" not in text
    assert json.loads(good.text)["role"] == "whatsit"


async def test_stranger_collection_404_and_signed_out_401(hb):
    from conftest import new_client

    await ready(hb)
    assert (await hb.client.post(chats(STRANGER))).status_code == 404
    assert (await hb.client.get(chats(STRANGER))).status_code == 404
    assert (await new_client(hb.app).post(chats(hb.collection))).status_code == 401


@pytest.mark.parametrize("path", ["/api/v1/chats/nope", "/api/v1/chats/nope/messages"])
async def test_chat_ids_must_be_uuids(hb, path):
    r = await hb.client.get(path) if path.endswith("nope") else await hb.client.post(path, json={})
    assert r.status_code == 422


async def test_delete_during_a_question_is_409_chatting(hb):
    provider = await ready(hb, FindFake(chat=[HANG]))
    chat_id = await start(hb.client, hb.collection)
    first = asyncio.create_task(hb.client.post(say(chat_id), json=body()))
    await provider.until(1)
    r = await hb.client.delete(f"/api/v1/chats/{chat_id}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "chatting"
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    async with asyncio.timeout(5):
        while hb.app.state.chatting:
            await asyncio.sleep(0.01)
    assert (await hb.client.delete(f"/api/v1/chats/{chat_id}")).status_code == 204


async def test_tidy_is_not_stored_when_the_chat_is_gone(hb):
    from whatsit.chat.propose import prepare
    from whatsit.chat.schema import Ledger, ProposalOut
    from whatsit.chat.store import own_chat

    drill = put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    state = hb.app.state
    chat = await own_chat(state.db, hb.user, chat_id, state.memberships)
    ledger = Ledger(items={"i1": dict(hb.fake.items[hb.collection][drill])})
    out = ProposalOut(**chat_proposal(chat_change("i1", name="Cordless drill")))
    made = await prepare(state, hb.user, chat, out, ledger, "rename it")
    assert made.tid and made.statements
    await state.db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
    await state.db.execute_atomic(made.statements)  # as the send would, after a delete
    assert await rows(hb, "tidies") == [] and await rows(hb, "tidy_items") == []


async def test_tidy_and_message_are_stored_together(hb):
    await ready(
        hb,
        FindFake(
            chat=looks(chat_reply("Ok.", proposal=chat_proposal(chat_change("i1", name="D"))))
        ),
    )
    put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    r = await hb.client.post(say(chat_id), json=body("rename the drill"))
    tid = r.json()["proposal"]["tidy_id"]
    stored = await rows(hb, "chat_messages")
    assert [m["tidy_id"] for m in stored if m["tidy_id"]] == [tid]
    assert len(await rows(hb, "tidies")) == 1


async def test_removed_owner_cannot_list_or_create(hb):
    await ready(hb)
    chat_id = await start(hb.client, hb.collection)
    hb.fake.keys[hb.key] = []
    await age_memberships(hb.app, 99999)
    assert (await hb.client.get(chats(hb.collection))).status_code == 404
    assert (await hb.client.post(chats(hb.collection))).status_code == 404
    assert len(await rows(hb, "chats")) == 1 and chat_id


async def test_follow_up_history_says_names_not_refs(hb):
    put(hb, "Drill")
    provider = await ready(hb, FindFake(chat=looks(chat_reply("It is [i1].", ["i1"]),
                                                  chat_reply("Which?"))))  # fmt: skip
    chat_id = await start(hb.client, hb.collection)
    assert (await hb.client.post(say(chat_id), json=body())).status_code == 200
    assert (await hb.client.post(say(chat_id), json=body("rename it"))).status_code == 200
    user = provider.prompts[-1][1]
    line = next(ln for ln in user.splitlines() if ln.startswith("Earlier messages"))
    assert "[i" not in line and "It is Drill" in line


async def test_collision_on_store_names_the_item(hb, monkeypatch):
    import whatsit.routes_chat as routes

    await ready(
        hb,
        FindFake(
            chat=looks(chat_reply("Ok.", proposal=chat_proposal(chat_change("i1", name="D 2"))))
        ),
    )
    drill = put(hb, "Drill")
    chat_id = await start(hb.client, hb.collection)
    real = routes.prepare

    async def prepared_then_opened_elsewhere(*args, **kw):
        got = await real(*args, **kw)
        await hb.app.state.db.execute(  # another tidy opens the item before the answer is stored
            "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, "
            "touched_at) VALUES ('other', ?, ?, 0, 0, 'x', 'x')",
            (hb.user.id, hb.collection),
        )
        await hb.app.state.db.execute(
            "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, "
            "position, state) VALUES ('oi', 'other', ?, ?, ?, 'Drill', 0, 'ready')",
            (hb.user.id, hb.collection, drill),
        )
        return got

    monkeypatch.setattr(routes, "prepare", prepared_then_opened_elsewhere)
    r = await hb.client.post(say(chat_id), json=body("rename the drill"))
    assert r.status_code == 200, r.text
    assert "Drill" in r.json()["text"] and "another tidy" in r.json()["text"]
    stored = await rows(hb, "chat_messages")
    assert json.loads(stored[-1]["skipped"]) == ["Drill"] and stored[-1]["tidy_id"] is None
