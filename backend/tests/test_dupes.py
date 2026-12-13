"""The duplicate check: what is flagged, when it is looked at again, and that it only reads."""

import ast
import json
import types
from pathlib import Path

import pytest
import respx
from fake_homebox import HB, new_id
from save_kit import open_world

import whatsit
from whatsit import drafts
from whatsit.db import utcnow
from whatsit.dupes import Checker, close_name, why_same
from whatsit.schemas import DraftEdit, User
from whatsit.sessions import find_draft, find_group

SRC = Path(whatsit.__file__).parent
WRITES = {
    "create_item", "update_item", "create_tag", "create_place", "attach_photo", "attach_link",
}  # fmt: skip


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        w.state.settings = types.SimpleNamespace(get=lambda: types.SimpleNamespace(homebox_url=HB))
        yield w
        await w.close()


def checker(w) -> Checker:
    return Checker(w.state, clock=w.clock)


async def prep(w, did: str, **value) -> None:
    """A draft that has not been checked, with these fields (and no others that could match)."""
    row = await w.draft(did)
    body = {**json.loads(row["value"]), "manufacturer": "", "model_number": "", "serial_number": ""}
    body.update(value)
    await w.db.execute(
        "UPDATE drafts SET value = ?, checks = '[\"unchecked\"]', checked_rev = NULL WHERE id = ?",
        (json.dumps(body), did),
    )


def stock(w, name: str, **fields) -> str:
    made = new_id()
    w.fake.items.setdefault(w.cid, {})[made] = {
        "id": made, "name": name, "quantity": 1, "tags": [], "attachments": [],
        "createdAt": "2026-01-01T00:00:00Z", **fields,
    }  # fmt: skip
    return made


async def result(w, did: str) -> tuple[list[dict], list[str], object]:
    row = await w.draft(did)
    return json.loads(row["duplicates"]), json.loads(row["checks"]), row["checked_rev"]


async def test_same_serial_is_duplicate(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="sn-7")
    other = stock(w, "Something else", serialNumber="SN-7")
    assert await checker(w).check(did) is True
    dupes, checks, rev = await result(w, did)
    assert [(d["kind"], d["id"], d["why"]) for d in dupes] == [("homebox", other, "serial")]
    assert dupes[0]["url"] == f"{HB}/item/{other}"
    assert "duplicate" in checks and "unchecked" not in checks
    assert rev == (await w.draft(did))["revision"]


async def test_model_and_maker_is_duplicate(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", manufacturer="Acme", model_number="H-1")
    stock(w, "Other", manufacturer="ACME", modelNumber="h-1")
    stock(w, "Another", manufacturer="Zed", modelNumber="H-1")
    await checker(w).check(did)
    dupes, _, _ = await result(w, did)
    assert [d["why"] for d in dupes] == ["model"] and dupes[0]["name"] == "Other"


def test_m3x8_and_m3x12_are_not_close():
    assert not close_name("Machine screw M3x8", "Machine screw M3x12")
    assert why_same({"name": "Screw", "size": "M3x8"}, {"name": "Screw, M3x12"}) is None
    assert why_same({"name": "Screw", "size": "M3x8"}, {"name": "Screw, M3x8"}) == "name"


async def test_close_name_is_duplicate(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Claw hammer")
    stock(w, "Claw hammers")
    await checker(w).check(did)
    dupes, checks, _ = await result(w, did)
    assert [d["why"] for d in dupes] == ["name"] and "duplicate" in checks


async def test_other_draft_in_session_is_duplicate(world):
    w = world
    first, second, skipped = await w.seed(drafts=3)
    for did in (first, second, skipped):
        await prep(w, did, name="Claw hammer")
    await w.db.execute("UPDATE drafts SET state = 'skipped' WHERE id = ?", (skipped,))
    await checker(w).check(first)
    dupes, checks, _ = await result(w, first)
    assert [(d["kind"], d["id"], d["url"]) for d in dupes] == [("draft", second, None)]
    assert "duplicate" in checks


async def test_candidates_are_opened_for_serial(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Nothing like it", serial_number="SN-99")
    other = stock(w, "Gadget", serialNumber="SN-99")
    await checker(w).check(did)
    paths = [c[1] for c in w.fake.calls]
    assert f"/v1/entities/{other}" in paths  # the search row has no serial: the item is opened
    dupes, _, _ = await result(w, did)
    assert [d["why"] for d in dupes] == ["serial"]
    assert paths.count(f"/v1/entities/{other}") == 1


async def test_dismissed_match_not_raised_again(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="SN-7")
    other = stock(w, "Hammer", serialNumber="SN-7")
    await w.db.execute("UPDATE drafts SET dismissed = ? WHERE id = ?", (json.dumps([other]), did))
    await checker(w).check(did)
    dupes, checks, _ = await result(w, did)
    assert dupes == [] and "duplicate" not in checks


async def test_edit_of_name_rechecks(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer")
    await checker(w).check(did)
    assert (await result(w, did))[2] is not None
    row = await find_draft(w.db, did)
    user = User(id=w.people["Alex"], name="Alex", email=None, is_admin=False)
    await drafts.edit(w.db, row, DraftEdit(revision=row.revision, description="Heavy."), user)
    assert (await result(w, did))[2] is not None  # not an identity field
    row = await find_draft(w.db, did)
    await drafts.edit(w.db, row, DraftEdit(revision=row.revision, name="Mallet"), user)
    _, checks, rev = await result(w, did)
    assert rev is None and "unchecked" in checks
    await checker(w).check(did)
    _, checks, rev = await result(w, did)
    assert rev is not None and "unchecked" not in checks


async def test_check_retries_when_homebox_down(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer")
    c = checker(w)
    w.fake.down = True
    await c.drain()
    assert (await result(w, did))[2] is None
    seen = len(w.fake.calls)
    await c.drain()
    assert len(w.fake.calls) == seen  # not yet
    w.clock.advance(30)
    await c.drain()
    assert len(w.fake.calls) > seen
    seen = len(w.fake.calls)
    w.fake.down = False
    w.clock.advance(59)
    await c.drain()
    assert len(w.fake.calls) == seen  # the second wait is 60
    w.clock.advance(1)
    await c.drain()
    assert (await result(w, did))[2] is not None


async def test_unchecked_is_never_sure(world):
    w = world
    [did] = await w.seed()
    group = (await w.draft(did))["group_id"]
    made = await drafts.add_by_hand(w.db, await find_group(w.db, group), "Pliers", 1)
    row = await w.draft(made.id)
    assert made.checks == ["unchecked"] and row["checked_rev"] is None


async def test_check_uses_reader_key_then_creator(world):
    w = world
    alex, bea = w.people["Alex"], w.people["Bea"]
    [did] = await w.seed()
    await prep(w, did, name="Hammer")
    await w.db.execute(
        "INSERT INTO jobs (id, kind, group_id, version, person_id, state, created_at) "
        "VALUES ('j1', 'recognise', (SELECT group_id FROM drafts WHERE id = ?), 1, ?, 'done', ?)",
        (did, bea, utcnow()),
    )
    await w.db.execute("UPDATE drafts SET job_id = 'j1' WHERE id = ?", (did,))
    await checker(w).check(did)
    assert w.state.memberships.asked == [bea]
    assert (await w.draft(did))["checked_by"] == bea
    w.state.memberships.asked.clear()
    w.state.memberships.rejected.add(bea)
    await prep(w, did, name="Hammer")
    assert await checker(w).check(did) is True
    assert w.state.memberships.asked == [bea, alex]
    assert (await w.draft(did))["checked_by"] == alex
    w.state.memberships.rejected.add(alex)
    await prep(w, did, name="Hammer")
    assert await checker(w).check(did) is False


async def test_check_lost_race_checks_again(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer")
    stock(w, "Anvil")
    flipped = []

    async def meanwhile(request):
        if not flipped:
            flipped.append(1)
            row = await w.draft(did)
            body = {**json.loads(row["value"]), "name": "Anvil"}
            await w.db.execute(
                "UPDATE drafts SET value = ?, revision = revision + 1 WHERE id = ?",
                (json.dumps(body), did),
            )
        return await w.fake._answer(request)

    w.fake.override = meanwhile
    assert await checker(w).check(did) is True
    dupes, checks, rev = await result(w, did)
    assert [d["name"] for d in dupes] == ["Anvil"] and "duplicate" in checks
    assert rev == (await w.draft(did))["revision"]


async def test_removing_new_tags_clears_check(world):
    w = world
    [did] = await w.seed()
    await w.db.execute(
        "UPDATE drafts SET checks = '[\"new_tag\"]', value = ? WHERE id = ?",
        (json.dumps({"name": "Hammer", "quantity": 1, "tags": [], "new_tags": ["Tools"]}), did),
    )
    row = await find_draft(w.db, did)
    user = User(id=w.people["Alex"], name="Alex", email=None, is_admin=False)
    out = await drafts.edit(w.db, row, DraftEdit(revision=row.revision, new_tags=[]), user)
    assert out.new_tags == [] and "new_tag" not in out.checks


async def test_different_dismisses_current_matches(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="SN-7")
    other = stock(w, "Hammer", serialNumber="SN-7")
    await checker(w).check(did)
    row = await find_draft(w.db, did)
    user = User(id=w.people["Alex"], name="Alex", email=None, is_admin=False)
    out = await drafts.edit(
        w.db, row, DraftEdit(revision=row.revision, dup_action="different"), user
    )
    assert out.duplicates == [] and "duplicate" not in out.checks
    assert json.loads((await w.draft(did))["dismissed"]) == [other]


async def test_checker_never_writes_to_homebox(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="SN-7")
    stock(w, "Hammer", serialNumber="SN-7")
    await checker(w).check(did)
    assert w.fake.calls and {c[0] for c in w.fake.calls} == {"GET"}
    tree = ast.parse((SRC / "dupes.py").read_text())
    called = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not called & WRITES


async def test_edit_after_a_check_keeps_the_result(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="SN-7")
    stock(w, "Hammer", serialNumber="SN-7")
    old = await find_draft(w.db, did)  # what a route loaded before the check finished
    await checker(w).check(did)
    user = User(id=w.people["Alex"], name="Alex", email=None, is_admin=False)
    await drafts.edit(w.db, old, DraftEdit(revision=old.revision, description="Heavy."), user)
    dupes, checks, rev = await result(w, did)
    assert rev is not None and "unchecked" not in checks
    assert "duplicate" in checks and len(dupes) == 1


async def test_different_after_a_check_dismisses_the_match(world):
    w = world
    [did] = await w.seed()
    await prep(w, did, name="Hammer", serial_number="SN-7")
    other = stock(w, "Hammer", serialNumber="SN-7")
    old = await find_draft(w.db, did)
    await checker(w).check(did)
    user = User(id=w.people["Alex"], name="Alex", email=None, is_admin=False)
    out = await drafts.edit(
        w.db, old, DraftEdit(revision=old.revision, dup_action="different"), user
    )
    assert "duplicate" not in out.checks and "unchecked" not in out.checks
    assert out.duplicates == [] and (await result(w, did))[2] is not None
    assert json.loads((await w.draft(did))["dismissed"]) == [other]
