"""Reading photos through the app: uploads never wait for it, and the routes around it."""

import ast
import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import age_memberships, connect_other
from jobs_kit import HANG, Clock, Fake, found
from pictures import jpeg
from shoot import make_group, new_id, pictures_done, put_photo, shot, start

import whatsit
from whatsit.jobs import Jobs

SRC = Path(whatsit.__file__).parent
FORBIDDEN = (
    "whatsit.ai",
    "whatsit.jobs",
    "whatsit.spending",
    "whatsit.recognise",
    "whatsit.drafts",
    "whatsit.labels",
    "whatsit.routes_labels",
    "whatsit.documents",
    "whatsit.routes_documents",
)


async def own(hb, provider=None):
    """Take the worker over: a fake clock, a fake AI, and no loop of its own."""
    app = hb.app
    await app.state.jobs.stop()
    await app.state.settings.update({"ai_send_tags": False})
    clock = Clock(datetime.now(UTC))
    jobs = Jobs(app.state, clock=clock, rng=lambda: 0.5)
    app.state.jobs = jobs
    app.state.pictures.on_ready[:] = [jobs.on_photo_ready]
    if provider is not None:
        app.state.ai._provider_for = lambda values: provider
    return jobs, clock


async def shoot(hb, **kw):
    sid, gid, pid, r = await shot(hb.client, hb.collection, jpeg(), **kw)
    assert r.status_code == 201
    assert await pictures_done(hb.app, pid) == "ready"
    return sid, gid, pid


# -- uploads never wait for the AI ---------------------------------------------------------------


async def test_upload_confirms_with_ai_unset(hb):
    sid, gid, pid = await shoot(hb)
    r = await hb.client.get("/api/v1/ai/status")
    assert r.status_code == 200 and r.json()["on"] is False
    assert r.json()["paused"]["reason"] == "ai_off"
    r = await hb.client.get(f"/api/v1/sessions/{sid}/drafts")
    ours = r.json()["groups"][gid]
    assert ours["state"] == "paused" and ours["message"].startswith("AI isn't set up")


async def test_upload_confirms_while_ai_hangs(hb):
    provider = Fake(HANG)
    await hb.app.state.settings.update({"ai_send_tags": False})
    hb.app.state.ai._provider_for = lambda values: provider
    sid, gid, pid = await shoot(hb)
    await hb.app.state.db.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00.000000Z'")
    hb.app.state.jobs.wake()
    await provider.until(1)  # the AI really is hanging on this group
    seen = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()
    assert seen["groups"][gid]["state"] == "reading"
    async with asyncio.timeout(5):
        r = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
        assert r.status_code == 201
        g = await hb.client.get(f"/api/v1/sessions/{sid}")
        assert g.status_code == 200


async def test_limit_pauses_jobs_not_uploads_or_saves(hb):
    jobs, clock = await own(hb, Fake())
    await hb.app.state.settings.update({"monthly_limit_usd": 0})
    sid, gid, pid = await shoot(hb)
    clock.advance(7)
    await jobs.drain()
    assert jobs.gate().reason == "limit"
    status = (await hb.client.get("/api/v1/ai/status")).json()
    assert status["paused"]["reason"] == "limit" and "1 January" in status["paused"]["message"]
    r = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
    assert r.status_code == 201
    assert await pictures_done(hb.app, r.pid) == "ready"  # else the group is still "waiting"
    await jobs.drain()
    r = await hb.client.post(f"/api/v1/groups/{gid}/drafts", json={"name": "Box", "quantity": 3})
    assert r.status_code == 201 and r.json()["by"] == "person" and r.json()["quantity"] == 3
    got = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()
    assert got["groups"][gid]["state"] == "done"  # their own draft; nothing waits to replace it
    assert [d["name"] for d in got["drafts"]] == ["Box"]


async def test_expired_homebox_key_still_reads(hb):
    provider = Fake([found(name="Hammer")])
    jobs, clock = await own(hb, provider)
    await hb.app.state.settings.update({"ai_send_tags": True})
    sid, gid, pid = await shoot(hb)
    hb.fake.keys[hb.key] = []  # Homebox no longer knows the key
    await age_memberships(hb.app, 9999)
    clock.advance(7)
    await jobs.drain()
    rows = await hb.app.state.db.fetchall("SELECT state FROM jobs")
    assert [r["state"] for r in rows] == ["done"]
    assert [r["value"] for r in await hb.app.state.db.fetchall("SELECT value FROM drafts")] == [
        '{"name": "Hammer", "description": "Steel head.", "manufacturer": "", '
        '"model_number": "", "serial_number": "", "size": "", "quantity": 1, "tags": [], '
        '"new_tags": [], "notes": ""}'
    ]


def _imports(module: str, seen: set[str]) -> None:
    if module in seen or not module.startswith("whatsit"):
        return
    seen.add(module)
    path = SRC.joinpath(*module.split(".")[1:])
    file = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    if not file.exists():
        return
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        else:
            continue
        for name in names:
            _imports(name, seen)


@pytest.mark.parametrize(
    "start_from",
    ["whatsit.routes_sessions", "whatsit.sessions", "whatsit.photos", "whatsit.pictures"],
)
def test_upload_routes_do_not_import_ai(start_from):
    seen: set[str] = set()
    _imports(start_from, seen)
    assert seen, "walked nothing"
    bad = sorted(m for m in seen if m.startswith(FORBIDDEN) or m == "whatsit.routes_ai")
    assert not bad, f"{start_from} reaches {bad}"


# -- the routes ----------------------------------------------------------------------------------


async def test_status_tells_non_admins_no_amounts(hb):
    jobs, clock = await own(hb, Fake())
    await hb.app.state.settings.update({"monthly_limit_usd": 0.5, "ai_provider": "anthropic"})
    await shoot(hb)
    r = await hb.client.get("/api/v1/ai/status")
    assert r.status_code == 200
    assert set(r.json()) == {"on", "provider", "sends", "paused"}
    assert "$" not in r.text and "usd" not in r.text.lower() and "0.5" not in r.text
    assert r.json()["on"] is True and r.json()["sends"]
    anonymous = hb.client.__class__(transport=hb.client._transport, base_url="https://test")
    assert (await anonymous.get("/api/v1/ai/status")).status_code == 401
    await anonymous.aclose()


async def test_recognise_needs_ai_and_photos(hb):
    sid, gid, pid = await shoot(hb)
    r = await hb.client.post(f"/api/v1/groups/{gid}/recognise")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_off"
    r = await hb.client.post(f"/api/v1/sessions/{sid}/recognise")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ai_off"
    jobs, clock = await own(hb, Fake())
    empty = await make_group(hb.client, sid)
    r = await hb.client.post(f"/api/v1/groups/{empty}/recognise")
    assert r.status_code == 409 and r.json()["error"]["code"] == "nothing_to_read"


async def test_read_again_and_read_everything(hb):
    provider = Fake([found(name="One")])
    jobs, clock = await own(hb, provider)
    sid, gid, pid = await shoot(hb)
    clock.advance(7)
    await jobs.drain()
    provider.plan = [[found(name="Two")]]
    r = await hb.client.post(f"/api/v1/groups/{gid}/recognise")
    assert r.status_code == 202
    await jobs.drain()
    got = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()
    assert [d["name"] for d in got["drafts"]] == ["Two"] and got["groups"][gid]["state"] == "done"
    # "Read everything" reads only what is unread or failed
    old = await make_group(hb.client, sid)
    stored = await put_photo(hb.client, sid, old, jpeg(), seq=9)
    await pictures_done(hb.app, stored.pid)
    await hb.app.state.db.execute(
        "UPDATE photo_groups SET created_at = '2020-01-01T00:00:00.000000Z' WHERE id = ?", (old,)
    )
    await hb.app.state.db.execute("DELETE FROM jobs WHERE group_id = ?", (old,))
    calls = provider.calls
    r = await hb.client.post(f"/api/v1/sessions/{sid}/recognise")
    assert r.status_code == 202
    await jobs.drain()
    assert provider.calls == calls + 1  # the old group, not the one already read


async def test_hand_draft_is_validated_and_shown(hb):
    sid, gid, pid = await shoot(hb)
    for body in (
        {"name": "", "quantity": 1},
        {"name": "  ", "quantity": 1},
        {"name": "x", "quantity": 0},
        {"name": "x", "z": 1},
    ):
        r = await hb.client.post(f"/api/v1/groups/{gid}/drafts", json=body)
        assert r.status_code == 422
    r = await hb.client.post(f"/api/v1/groups/{gid}/drafts", json={"name": " <b>Box</b> "})
    assert r.status_code == 201 and r.json()["name"] == "<b>Box</b>" and r.json()["quantity"] == 1
    assert r.json()["checks"] == ["unchecked"]  # as made: the checker may finish at any moment
    got = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()
    assert got["groups"][gid]["state"] == "done"  # a person's draft: nothing for AI to do
    assert await hb.app.state.db.fetchall("SELECT 1 FROM jobs WHERE state IN ('queued')") == []


async def test_delete_and_restore_tell_the_worker_and_survive_its_failure(hb):
    sid, gid, pid = await shoot(hb)
    seen = []

    async def spy(group_id):
        seen.append(group_id)

    hb.app.state.jobs.touch = spy
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    assert (await hb.client.post(f"/api/v1/photos/{pid}/restore")).status_code == 204
    assert seen == [gid, gid]

    async def broken(group_id):
        raise RuntimeError("worker down")

    hb.app.state.jobs.touch = broken
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204


async def test_failed_touch_does_not_fail_the_delete(hb):
    sid, gid, pid = await shoot(hb)
    del hb.app.state.jobs  # not even there
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    row = await hb.app.state.db.fetchone("SELECT deleted_at FROM photos WHERE id = ?", (pid,))
    assert row["deleted_at"] is not None
    hb.app.state.jobs = Jobs(hb.app.state)  # so the app can shut down


async def test_a_settings_change_wakes_the_worker(hb):
    admin, _ = await connect_other(hb, "bea-key-0002", "Bea")
    seen = []
    hb.app.state.jobs.wake = lambda: seen.append("wake")
    r = await admin.put("/api/v1/settings", json={"monthly_limit_usd": 3})
    assert r.status_code == 200 and seen == ["wake"]
    await admin.aclose()


async def test_drafts_of_other_sessions_are_not_shown(hb):
    sid, gid, pid = await shoot(hb)
    other = await start(hb.client, hb.collection)
    og = await make_group(hb.client, other, new_id())
    await hb.client.post(f"/api/v1/groups/{og}/drafts", json={"name": "Elsewhere"})
    got = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()
    assert got["drafts"] == []
