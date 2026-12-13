"""Auto-save: sure items go to Homebox without a click, only while a person has it switched on."""

import ast
import json
import re
from pathlib import Path

import pytest
import respx
from save_kit import KEYS, SESSION, open_world
from test_approve_sure import sure_draft
from test_drafts_review import draft_row, seed
from test_saving import RECONNECT, kill_at

import whatsit
from whatsit.autosave import consider
from whatsit.homebox_client import HomeboxClient
from whatsit.saving import CHECK_HOMEBOX
from whatsit.sessions import BLOCKERS

SRC = Path(whatsit.__file__).parent
ON_AT = "2026-12-12T10:00:00.000000Z"
LATER = "2026-12-12T10:00:01.000000Z"


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        w.state.saver = w.saver()
        yield w
        await w.close()


async def arm(w, did, *, by="Alex", on=True, **cols):
    """A fresh sure draft of a session that has auto-save on (columns of either can be changed)."""
    cols = {
        "state": "ready", "approved_by": None, "approved_at": None, "approved_how": None,
        "checks": "[]", "checked_rev": 1, "revision": 1, "touched_at": None,
        "created_at": LATER, **cols,
    }  # fmt: skip
    sets = ", ".join(f"{c} = ?" for c in cols)
    await w.db.execute(f"UPDATE drafts SET {sets} WHERE id = ?", (*cols.values(), did))
    await w.db.execute(
        "UPDATE sessions SET auto_save_by = ?, auto_save_at = ? WHERE id = ?",
        (w.people[by] if on else None, ON_AT if on else None, SESSION),
    )


@pytest.mark.parametrize(
    "cols",
    [
        {"on": False},
        *[{"checks": json.dumps([b])} for b in BLOCKERS],
        {"checked_rev": None},
        {"touched_at": ON_AT},
        {"created_at": "2026-12-12T09:59:59.000000Z"},  # read before the switch went on
        {"target_id": "item-1"},
    ],
    ids=lambda c: next(iter(c)) + str(next(iter(c.values())))[:12],
)
async def test_auto_save_needs_switch_and_sure(world, cols):
    w = world
    (did,) = await w.seed()
    await arm(w, did, **cols)
    assert await consider(w.state, did) is False
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["approved_by"], row["approved_how"]) == ("ready", None, None)
    assert w.fake.posts == [] and w.items() == []


async def test_auto_save_when_all_met_saves_once(world):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did) is True
    assert await consider(w.state, did) is False  # already taken
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["approved_how"], row["approved_by"]) == (
        "saved", "auto", w.people["Alex"],
    )  # fmt: skip
    assert len(w.items()) == 1 and len(w.fake.posts) == 1


async def test_auto_save_off_by_default(hb):
    sid, gid, pid, did = await seed(hb)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    r = await hb.client.get(f"/api/v1/sessions/{sid}")
    assert r.json()["auto_save"] is None
    assert await consider(hb.app.state, did) is False
    assert (await draft_row(hb, did))["state"] == "ready"
    other = await sure_draft(hb, sid, gid, pid, name="Mallet")
    assert await consider(hb.app.state, other) is False


async def test_auto_save_route_switches_and_stamps(hb):
    sid, _, _, did = await seed(hb)
    r = await hb.client.put(f"/api/v1/sessions/{sid}/auto-save", json={"on": True})
    assert r.status_code == 200
    shown = r.json()["auto_save"]
    assert shown["by"] == hb.user.name and shown["at"]
    row = await hb.app.state.db.fetchone("SELECT * FROM sessions WHERE id = ?", (sid,))
    assert row["auto_save_by"] == hb.user.id and row["auto_save_at"] == shown["at"]
    r = await hb.client.put(f"/api/v1/sessions/{sid}/auto-save", json={"on": False})
    assert r.json()["auto_save"] is None
    row = await hb.app.state.db.fetchone("SELECT * FROM sessions WHERE id = ?", (sid,))
    assert row["auto_save_by"] is None and row["auto_save_at"] is None
    assert (await draft_row(hb, did))["state"] == "ready"  # switching on approves nothing


async def test_turning_on_needs_working_key(hb):
    sid, _, _, _ = await seed(hb)
    await hb.app.state.db.execute("UPDATE users SET homebox_rejected_at = '2026-12-12T10:00:00Z'")
    r = await hb.client.put(f"/api/v1/sessions/{sid}/auto-save", json={"on": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "homebox_reconnect"
    row = await hb.app.state.db.fetchone("SELECT * FROM sessions WHERE id = ?", (sid,))
    assert row["auto_save_by"] is None and row["auto_save_at"] is None


@pytest.mark.parametrize("stage", ["approved", "saving"])
async def test_switch_off_stops_pending_auto_saves(world, stage):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did)
    if stage == "approved":  # waiting, not yet claimed
        await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    await w.db.execute("UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL")
    if stage == "approved":
        await w.state.saver.save_session(SESSION)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["approved_by"], row["approved_how"], row["problem"]) == (
        "ready", None, None, None,
    )  # fmt: skip
    assert w.fake.posts == [] and w.items() == []


async def test_switch_off_during_recheck_creates_nothing(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did)
    real = w.state.checker.check

    async def switching_off(draft_id):
        made = await real(draft_id)
        await w.db.execute("UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL")
        return made

    monkeypatch.setattr(w.state.checker, "check", switching_off)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["approved_by"], row["approved_how"]) == ("ready", None, None)
    assert w.fake.posts == [] and w.items() == []
    assert await w.steps(did) == {}


@pytest.mark.parametrize("stage", ["approved", "saving"])
async def test_off_then_on_again_releases_nothing_approved_before(world, stage):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did)
    if stage == "approved":
        await w.db.execute("UPDATE drafts SET state = 'approved' WHERE id = ?", (did,))
    await w.db.execute("UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL")
    await w.db.execute(
        "UPDATE sessions SET auto_save_by = ?, auto_save_at = ?",
        (w.people["Alex"], "2026-12-12T10:05:00.000000Z"),
    )
    if stage == "approved":
        await w.state.saver.save_session(SESSION)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["approved_by"], row["approved_how"]) == ("ready", None, None)
    assert w.fake.posts == [] and w.items() == []


async def test_set_auto_save_off_clears_and_on_stamps_fresh(hb):
    sid, _, _, _ = await seed(hb)
    url = f"/api/v1/sessions/{sid}/auto-save"
    first = (await hb.client.put(url, json={"on": True})).json()["auto_save"]["at"]
    await hb.client.put(url, json={"on": False})
    again = (await hb.client.put(url, json={"on": True})).json()["auto_save"]["at"]
    assert again > first


async def test_started_create_never_sent_checks_switch_on_retry(world):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did)
    await w.db.execute(  # died after recording the create, before sending it
        "INSERT INTO save_steps (draft_id, step, marker, outcome, started_at) "
        "VALUES (?, 'create', 'whatsit:abc', 'started', '2026-12-12T10:00:02.000000Z')",
        (did,),
    )
    await w.db.execute("UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL")
    w.clock.advance(60)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["problem"]) == ("save_failed", CHECK_HOMEBOX.format(name="Hammer"))
    assert w.fake.posts == [] and w.items() == []
    assert await w.steps(did) == {"create": "started"}


async def test_lost_answer_switch_off_keeps_create_and_says_check_homebox(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    real = HomeboxClient.newest_items

    async def blind(self, n):
        return []  # the marker search misses

    monkeypatch.setattr(HomeboxClient, "newest_items", blind)
    w.fake.lose_answer = True
    assert await consider(w.state, did)
    await w.state.saver.drain()
    w.fake.lose_answer = False
    assert len(w.fake.posts) == 1 and len(w.items()) == 1
    await w.db.execute("UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL")
    w.clock.advance(60)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert (row["state"], row["problem"]) == ("save_failed", CHECK_HOMEBOX.format(name="Hammer"))
    assert await w.steps(did) == {"create": "started"} and len(w.fake.posts) == 1
    monkeypatch.setattr(HomeboxClient, "newest_items", real)  # now the list shows it
    await w.db.execute("UPDATE drafts SET approved_how = 'one' WHERE id = ?", (did,))
    w.clock.advance(60)
    await w.state.saver.save_session(SESSION)
    await w.state.saver.drain()
    assert (await w.draft(did))["state"] == "saved"
    assert len(w.fake.posts) == 1 and len(w.items()) == 1


async def test_auto_save_uses_only_switchers_key(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    await arm(w, did, by="Bea")
    keys = []
    real = HomeboxClient.create_item

    async def watching(self, *a, **kw):
        keys.append(self._token)
        return await real(self, *a, **kw)

    monkeypatch.setattr(HomeboxClient, "create_item", watching)
    assert await consider(w.state, did)
    await w.state.saver.drain()
    assert keys == [KEYS["Bea"]]
    assert (await w.draft(did))["approved_by"] == w.people["Bea"]


async def test_expired_switcher_key_waits_and_nobody_elses_is_used(world):
    w = world
    (did,) = await w.seed()
    await arm(w, did, by="Bea")
    w.fake.keys.pop(KEYS["Bea"])  # Homebox turns Bea's key down; Alex's still works
    assert await consider(w.state, did)
    await w.state.saver.drain()
    row = await w.draft(did)
    assert row["state"] == "saving" and row["problem"] == RECONNECT.format(name="Bea")
    assert w.fake.posts == [] and w.items() == []
    assert not [c for c in w.fake.calls if c[2] == KEYS["Alex"] and c[0] != "GET"]
    w.fake.keys[KEYS["Bea"]] = w.fake.keys[KEYS["Alex"]]  # she reconnects
    w.clock.advance(10_000)
    w.state.saver.wake()
    await w.state.saver.drain()
    row = await w.draft(did)
    assert row["state"] == "saved" and row["approved_by"] == w.people["Bea"]
    assert len(w.items()) == 1


async def test_auto_save_survives_restart_once(world, monkeypatch):
    w = world
    (did,) = await w.seed()
    await arm(w, did)
    assert await consider(w.state, did)
    undo = kill_at(monkeypatch, w, "create_item", "wrote")
    with pytest.raises(BaseException) as died:
        await w.state.saver.drain()
    assert type(died.value).__name__ == "Killed"
    undo()
    w.clock.advance(31)
    await w.saver().drain()  # a new process, same files
    assert (await w.draft(did))["state"] == "saved" and len(w.items()) == 1
    assert len(w.fake.posts) == 1


AUTO_SQL = re.compile(r"approved_how\s*=\s*'auto'", re.I)


def test_auto_approval_only_in_autosave():
    calls, sql = set(), set()
    for file in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", None))
                args = [*node.args, *(k.value for k in node.keywords)]
                if name == "_approved" and any(
                    (isinstance(a, ast.Constant) and a.value == "auto")
                    or (isinstance(a, ast.Name) and a.id == "AUTO")
                    for a in args
                ):
                    calls.add(file.name)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if AUTO_SQL.search(node.value):
                    sql.add(file.name)
    assert calls == {"autosave.py"}
    assert sql <= {"autosave.py"}
