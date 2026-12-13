"""Find by photo through the app: members only, one at a time, forgotten, read-only."""

import asyncio
import logging
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import new_client
from fake_ai import SECRET, FindFake, look_reply
from fake_homebox import new_id
from jobs_kit import HANG
from pictures import jpeg
from shoot import second_person

from whatsit.ai.types import AiError
from whatsit.spending import Paused

STRANGER = "00000000-0000-0000-0000-00000000cccc"


def url(cid) -> str:
    return f"/api/v1/collections/{cid}/find"


async def ready(hb, provider=None, **settings):
    provider = provider or FindFake()
    hb.app.state.ai._provider_for = lambda values: provider
    await hb.app.state.settings.update({"ai_provider": "anthropic", **settings})
    shelf = hb.fake.place("Shelf A")
    hb.fake.trees[hb.collection] = [hb.fake.place("Garage", [shelf])]
    item_id = new_id()
    hb.fake.items.setdefault(hb.collection, {})[item_id] = {
        "id": item_id, "name": "Bosch drill", "createdAt": "2026-06-10T00:00:00Z",
        "archived": False, "manufacturer": "Bosch", "modelNumber": "", "serialNumber": "",
        "description": "", "location": {"id": shelf["id"]},
    }  # fmt: skip
    return provider, item_id


async def tables(db) -> dict[str, list]:
    names = await db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
    out = {}
    for row in names:
        name = row["name"]
        if name in ("ai_usage",) or name.startswith("sqlite_"):
            continue
        out[name] = [tuple(r) for r in await db.fetchall(f'SELECT * FROM "{name}"')]
    return out


def files(hb) -> set[Path]:
    return {p for p in Path(hb.app.state.data_dir).rglob("*") if p.is_file()}


async def test_find_gives_the_item_with_its_place(hb):
    _, item = await ready(hb)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "found"
    assert [(x["id"], x["place"]) for x in body["results"]] == [(item, ["Garage", "Shelf A"])]


async def test_stranger_gets_404_no_ai_no_homebox(hb):
    provider, _ = await ready(hb)
    bea, _ = await second_person(hb)
    hb.fake.keys["bea-key-0002"].clear()
    hb.fake.calls.clear()
    r = await bea.post(url(hb.collection), content=jpeg())
    other = await bea.post(url(STRANGER), content=jpeg())
    assert r.status_code == 404 and r.json() == other.json()
    assert provider.sent == []
    assert not [c for c in hb.fake.calls if c[1].startswith("/v1/entities")]


async def test_signed_out_401(hb):

    await ready(hb)
    r = await new_client(hb.app).post(url(hb.collection), content=jpeg())
    assert r.status_code == 401


async def test_paused_409_with_find_message(hb):
    provider, _ = await ready(hb, monthly_limit_usd=0.000001)
    r = await hb.client.post(url(hb.collection), content=jpeg())  # the limit holds it
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert (
        "limit" in r.json()["error"]["message"] and "Find is paused" in r.json()["error"]["message"]
    )
    assert provider.sent == []
    await hb.app.state.settings.update({"monthly_limit_usd": None})
    hb.app.state.ai._provider_for = lambda values: None  # AI off
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert r.json()["error"]["message"] == "AI isn't set up, so Find can't look at photos."
    hb.app.state.ai._provider_for = lambda values: provider  # gate closed by a failed key
    jobs = hb.app.state.jobs
    jobs._close("bad_key", None, jobs._fp())
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert r.json()["error"]["message"] == jobs.gate().message
    assert provider.sent == []


async def test_second_find_same_person_409(hb):
    provider, _ = await ready(hb, FindFake(look=[HANG]))
    first = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409 and r.json()["error"]["code"] == "finding"
    assert r.json()["error"]["message"] == "Already finding something."
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


async def test_other_person_can_find_meanwhile(hb):
    provider, _ = await ready(hb, FindFake(look=[HANG, look_reply()]))
    bea, _ = await second_person(hb)
    first = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    r = await bea.post(url(hb.collection), content=jpeg())
    assert r.status_code == 200, r.text
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


async def test_too_large_or_not_a_photo_refused_before_ai(hb, monkeypatch):
    provider, _ = await ready(hb)
    import whatsit.routes_find as routes

    monkeypatch.setattr(routes, "MAX_FIND_BYTES", 1000)
    r = await hb.client.post(url(hb.collection), content=b"x" * 1001)
    assert r.status_code == 413 and r.json()["error"]["code"] == "picture_too_large"
    r = await hb.client.post(url(hb.collection), content=b"not a picture")
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_a_photo"
    assert provider.sent == []
    monkeypatch.undo()  # and neither refusal left the person stuck as busy
    assert (await hb.client.post(url(hb.collection), content=jpeg())).status_code == 200


async def test_ai_failure_is_502_ai_failed(hb):
    await ready(hb, FindFake(look=[AiError("connection", message=SECRET)]))
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 502 and r.json()["error"]["code"] == "ai_failed"
    assert SECRET not in r.text


async def test_slow_ai_504(hb, monkeypatch):
    import whatsit.routes_find as routes

    monkeypatch.setattr(routes, "FIND_SECONDS", 0.2)
    await ready(hb, FindFake(look=[HANG]))
    async with asyncio.timeout(10):  # fails, not hangs, when the limit is gone
        r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 504 and r.json()["error"]["code"] == "find_slow"
    assert r.json()["error"]["message"] == "That took too long. Try again."
    assert not hb.app.state.finding
    states = [u["state"] for u in await hb.app.state.db.fetchall("SELECT state FROM ai_usage")]
    assert "reserved" not in states


async def test_cancel_leaves_no_reservation(hb):
    provider, _ = await ready(hb, FindFake(look=[HANG]))
    task = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    async with asyncio.timeout(5):
        while hb.app.state.finding:
            await asyncio.sleep(0.01)
    states = [u["state"] for u in await hb.app.state.db.fetchall("SELECT state FROM ai_usage")]
    assert "reserved" not in states


async def test_nothing_stored(hb):
    await ready(hb)
    await hb.client.post(url(hb.collection), content=jpeg())  # warm up what is cached
    before, seen = await tables(hb.app.state.db), files(hb)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 200
    assert await tables(hb.app.state.db) == before
    assert files(hb) == seen
    assert hb.fake.puts == [] and hb.fake.posts == []
    assert len(await hb.app.state.db.fetchall("SELECT id FROM ai_usage")) == 4  # only spending


async def test_photo_and_key_not_in_logs_or_errors(hb, caplog):
    caplog.set_level(logging.DEBUG)
    await ready(hb, FindFake(look=[AiError("rejected", message=SECRET), look_reply()]))
    data = jpeg()
    bad = await hb.client.post(url(hb.collection), content=data)
    good = await hb.client.post(url(hb.collection), content=data)
    for text in (bad.text, good.text, caplog.text):
        assert SECRET not in text and data[:40].hex() not in text and "/9j/" not in text
    assert "photo" not in caplog.text.lower() or "not_a_photo" in caplog.text


async def test_shooting_unaffected_while_finding(hb):
    from shoot import shot

    provider, _ = await ready(hb, FindFake(look=[HANG]))
    task = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    _, _, _, r = await shot(hb.client, hb.collection, jpeg())
    assert r.status_code == 201
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def close(hb, reason, *, until=None):
    jobs = hb.app.state.jobs
    jobs._close(reason, until, jobs._fp())
    return jobs


@pytest.mark.parametrize("reason", ["bad_key", "unsupported", "no_price"])
async def test_lasting_pauses_block_find(hb, reason):
    provider, _ = await ready(hb)
    jobs = close(hb, reason)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_paused"
    assert r.json()["error"]["message"] == jobs.message(reason)
    assert provider.sent == []


async def test_busy_blocks_until_its_retry_time(hb):
    provider, _ = await ready(hb)
    soon = hb.app.state.jobs.now() + timedelta(minutes=5)
    close(hb, "busy", until=soon)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409 and provider.sent == []
    close(hb, "busy", until=hb.app.state.jobs.now() - timedelta(seconds=1))
    assert (await hb.client.post(url(hb.collection), content=jpeg())).status_code == 200


@pytest.mark.parametrize("reason", ["unreachable", "no_credit"])
async def test_transient_pause_is_tried_once_and_reopens_on_success(hb, reason):
    provider, _ = await ready(hb)
    jobs = close(hb, reason)
    assert jobs.gate() is not None
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 200 and provider.sent
    assert jobs.gate() is None


@pytest.mark.parametrize("reason", ["unreachable", "no_credit"])
async def test_transient_pause_failing_gives_plain_502_and_leaves_the_gate(hb, reason):
    await ready(hb, FindFake(look=[AiError("connection", message=SECRET)]))
    jobs = close(hb, reason)
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 502 and r.json()["error"]["code"] == "ai_failed"
    assert r.json()["error"]["message"] == "AI couldn't be reached. Try again in a moment."
    assert SECRET not in r.text
    assert jobs.gate() is not None and jobs.gate().reason == reason
    assert not hb.app.state.finding


async def test_busy_check_comes_before_the_body_is_read(hb):
    provider, _ = await ready(hb, FindFake(look=[HANG]))
    first = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    read = []

    async def body():
        read.append(1)
        yield jpeg()

    r = await hb.client.post(url(hb.collection), content=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "finding"
    assert read == []
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


async def test_find_hitting_the_limit_closes_the_gate(hb):
    await ready(hb, monthly_limit_usd=0.000001)
    jobs = hb.app.state.jobs
    assert jobs.gate() is None
    r = await hb.client.post(url(hb.collection), content=jpeg())
    assert r.status_code == 409
    assert jobs.gate() is not None and jobs.gate().reason == "limit"
    status = (await hb.client.get("/api/v1/ai/status")).json()
    assert status["paused"]["reason"] == "limit"
    jobs.answered()  # money is free again once a call settles
    assert jobs.gate() is None


async def test_answered_under_old_settings_leaves_a_newer_gate(hb):
    await ready(hb)
    jobs = hb.app.state.jobs
    old = jobs.fingerprint()
    await hb.app.state.settings.update({"ai_model": "other-model"})
    jobs.paused_outside("limit", jobs.fingerprint())
    assert jobs.gate() is not None
    jobs.answered(old)  # a late success under the old settings
    assert jobs.gate() is not None
    jobs.answered(jobs.fingerprint())
    assert jobs.gate() is None


async def test_paused_outside_closes_no_price_until_something_changes(hb):
    await ready(hb)
    jobs = hb.app.state.jobs
    jobs.paused_outside("no_price", jobs.fingerprint())
    assert jobs.gate().reason == "no_price"
    jobs.wake()  # settings changed
    assert jobs.gate() is None
    jobs.paused_outside("ai_off", jobs.fingerprint())  # needs no gate: read from the settings
    assert jobs.gate() is None


async def test_late_find_after_settings_change_leaves_gate_open(hb):
    await ready(hb)
    state = hb.app.state
    release = asyncio.Event()

    async def late(*args, **kwargs):
        await release.wait()
        raise Paused("limit")

    state.ai.generate = late
    task = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    for _ in range(200):
        if state.finding:
            break
        await asyncio.sleep(0.01)
    await state.settings.update({"monthly_limit_usd": 50, "ai_model": "other-model"})
    release.set()
    r = await task
    assert r.status_code == 409
    assert state.jobs.gate() is None


async def test_paused_outside_ignores_other_provider_or_model(hb):
    await ready(hb)
    jobs = hb.app.state.jobs
    old = jobs.fingerprint()
    await hb.app.state.settings.update({"ai_model": "another-model"})
    jobs.paused_outside("limit", old)
    jobs.paused_outside("no_price", old)
    assert jobs.gate() is None
    jobs.paused_outside("limit", jobs.fingerprint())
    assert jobs.gate().reason == "limit"


async def test_find_success_keeps_fresh_busy_gate(hb):
    provider, _ = await ready(hb)
    provider.hold = asyncio.Event()
    task = asyncio.create_task(hb.client.post(url(hb.collection), content=jpeg()))
    await provider.until(1)
    jobs = close(hb, "busy", until=jobs_now(hb) + timedelta(seconds=60))  # a job met a busy service
    provider.hold.set()
    assert (await task).status_code == 200
    assert jobs.gate() is not None and jobs.gate().reason == "busy"


def jobs_now(hb):
    return hb.app.state.jobs.now()
