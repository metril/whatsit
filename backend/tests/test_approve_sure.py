"""Approve every sure draft: only the sure ones, once each, and nothing goes to Homebox."""

import ast
import asyncio
import re
from pathlib import Path

import pytest
from shoot import add_draft
from test_drafts_review import code, draft_row, seed

import whatsit
from whatsit.sessions import BLOCKERS, is_sure

SRC = Path(whatsit.__file__).parent


@pytest.mark.parametrize(
    ("checks", "name", "checked_rev", "target_id", "sure"),
    [
        *[([b], "Hammer", 1, None, False) for b in BLOCKERS],
        ([], "Hammer", None, None, False),  # edited since the last check
        ([], "Hammer", 1, "item-1", False),
        ([], "  ", 1, None, False),
        ([], "Hammer", 1, None, True),
        (["assortment"], "Hammer", 1, None, True),
    ],
)
def test_is_sure_table(checks, name, checked_rev, target_id, sure):
    assert is_sure(checks=checks, name=name, checked_rev=checked_rev, target_id=target_id) is sure


async def sure_draft(hb, sid, gid, pid, name="Hammer", **kw):
    did = await add_draft(hb.app.state.db, sid, gid, pid, name=name)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    for column, value in kw.items():
        await hb.app.state.db.execute(f"UPDATE drafts SET {column} = ? WHERE id = ?", (value, did))
    return did


async def sure_all(hb, sid):
    return await hb.client.post(f"/api/v1/sessions/{sid}/approve-sure")


async def test_approve_sure_takes_only_sure(hb):
    sid, gid, pid, first = await seed(hb)
    db = hb.app.state.db
    await db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (first,))
    unsure = await sure_draft(hb, sid, gid, pid, checks='["ai_unsure"]')
    unchecked = await sure_draft(hb, sid, gid, pid, checks='["unchecked"]')
    targeted = await sure_draft(hb, sid, gid, pid, target_id="item-1")
    r = await sure_all(hb, sid)
    assert r.status_code == 200 and r.json() == {"approved": 1, "left": 3}
    row = await draft_row(hb, first)
    assert (row["state"], row["approved_how"], row["revision"]) == ("approved", "sure", 2)
    assert row["approved_by"] is not None and row["approved_at"] is not None
    for did in (unsure, unchecked, targeted):
        assert (await draft_row(hb, did))["state"] == "ready"
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"]
    assert {d["id"]: d["sure"] for d in shown} == {
        first: True, unsure: False, unchecked: False, targeted: False
    }  # fmt: skip


async def test_approve_one_says_one(hb):
    _, _, _, did = await seed(hb)
    assert (await hb.client.post(f"/api/v1/drafts/{did}/approve", json={"revision": 1})).is_success
    assert (await draft_row(hb, did))["approved_how"] == "one"


async def test_unplaced_sure_draft_stays_and_counts(hb):
    sid, _, _, did = await seed(hb, place=False)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    r = await sure_all(hb, sid)
    assert r.json() == {"approved": 0, "left": 1}
    assert (await draft_row(hb, did))["state"] == "ready"


async def test_parallel_approve_sure_once_each(hb):
    sid, gid, pid, first = await seed(hb)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (first,))
    ids = [first] + [await sure_draft(hb, sid, gid, pid, name=f"Item {n}") for n in range(5)]
    answers = await asyncio.gather(*(sure_all(hb, sid) for _ in range(10)))
    assert all(a.status_code == 200 for a in answers)
    assert sum(a.json()["approved"] for a in answers) == len(ids)
    for did in ids:
        row = await draft_row(hb, did)
        assert (row["state"], row["revision"]) == ("approved", 2)


async def test_approve_sure_skips_changed_draft(hb, monkeypatch):
    from whatsit import drafts

    sid, gid, pid, first = await seed(hb)
    db = hb.app.state.db
    await db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (first,))
    other = await sure_draft(hb, sid, gid, pid, name="Mallet")
    real = drafts._change

    async def changing(db_, draft, revision, *a, **kw):
        if draft.id == first:  # someone edits it after it was read
            await db.execute("UPDATE drafts SET revision = revision + 1 WHERE id = ?", (first,))
        return await real(db_, draft, revision, *a, **kw)

    monkeypatch.setattr(drafts, "_change", changing)
    r = await sure_all(hb, sid)
    assert r.json() == {"approved": 1, "left": 1}
    assert (await draft_row(hb, first))["state"] == "ready"
    assert (await draft_row(hb, other))["state"] == "approved"


async def test_approve_sure_needs_homebox_key(hb):
    sid, _, _, did = await seed(hb)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    await hb.app.state.db.execute("UPDATE users SET homebox_rejected_at = '2026-12-12T10:00:00Z'")
    r = await sure_all(hb, sid)
    assert r.status_code == 409 and code(r) == "homebox_reconnect"
    assert (await draft_row(hb, did))["state"] == "ready"


async def test_approve_sure_writes_nothing_to_homebox(hb):
    sid, _, _, did = await seed(hb)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    hb.fake.calls.clear()
    assert (await sure_all(hb, sid)).json()["approved"] == 1
    assert [c for c in hb.fake.calls if c[0] != "GET"] == []
    assert hb.fake.posts == []


_SQL_SURE = re.compile(r"""approved_how\s*=\s*['"]sure['"]""", re.IGNORECASE)


class _Sure(ast.NodeVisitor):
    """Every way a draft can be approved as "sure", with the function it sits in."""

    def __init__(self, path: Path) -> None:
        self.path, self.stack, self.found = path, [], []

    def _hit(self) -> None:
        self.found.append((self.path, self.stack[-1] if self.stack else None))

    def _function(self, node) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_Constant(self, node: ast.Constant) -> None:
        if node.value == "sure" or (isinstance(node.value, str) and _SQL_SURE.search(node.value)):
            if (self.path.name, bool(self.stack)) != ("saving.py", False):  # BULK = "sure"
                self._hit()

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == "BULK" and self.path.name != "saving.py":
            self._hit()

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "BULK" and self.path.name != "saving.py":
            self._hit()
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        # `from whatsit.drafts import _approved as ap` would hide the calls from visit_Call
        if any(a.name == "_approved" and a.asname for a in node.names):
            self._hit()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if (isinstance(func, ast.Name) and func.id == "_approved") or (
            isinstance(func, ast.Attribute) and func.attr == "_approved"
        ):
            how = node.args[4] if len(node.args) > 4 else None
            how = how or next((k.value for k in node.keywords if k.arg == "how"), None)
            fine = (isinstance(how, ast.Constant) and how.value == "one") or (
                isinstance(how, ast.Name) and how.id == "AUTO"
            )
            if not fine:
                self._hit()
        self.generic_visit(node)


def test_bulk_approval_goes_through_is_sure():
    """Every way to approve a draft as "sure" sits in `approve_sure`, which asks `is_sure`. Every
    module is scanned except tidy, which has its own "sure" and must never touch draft approval."""
    found: list[tuple[Path, str | None]] = []
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if "tidy" in path.relative_to(SRC).parts[:1]:
            assert "approved_how" not in text and "_approved" not in text, path
            continue
        visitor = _Sure(path)
        visitor.visit(ast.parse(text))
        found += visitor.found
    assert found and {f for _, f in found} == {"approve_sure"}, found
    assert {p.name for p, _ in found} == {"drafts.py"}
    drafts_tree = ast.parse((SRC / "drafts.py").read_text())
    fn = next(
        n
        for n in ast.walk(drafts_tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "approve_sure"
    )
    assert "sure_row" in {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    sure_row = next(
        n for n in ast.walk(drafts_tree) if isinstance(n, ast.FunctionDef) and n.name == "sure_row"
    )
    assert "is_sure" in {n.id for n in ast.walk(sure_row) if isinstance(n, ast.Name)}


async def test_approve_sure_ignores_drafts_the_sheet_hides(hb):
    """A hand draft in a group whose photos were all removed is not on the sheet, so it is
    neither approved nor counted in `left`."""
    sid, gid, pid, _ = await seed(hb)
    db = hb.app.state.db
    await db.execute("UPDATE drafts SET state = 'skipped'")
    hand = await sure_draft(hb, sid, gid, None, name="Hammer")
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).is_success
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/drafts")).json()["drafts"]
    assert shown == []
    r = await sure_all(hb, sid)
    assert r.json() == {"approved": 0, "left": 0}
    assert (await draft_row(hb, hand))["state"] == "ready"


async def test_approve_sure_skips_a_draft_being_corrected(hb):
    sid, _, _, did = await seed(hb)
    await hb.app.state.db.execute("UPDATE drafts SET checked_rev = 1 WHERE id = ?", (did,))
    r = await hb.client.post(f"/api/v1/drafts/{did}/correct", json={"revision": 1, "words": "A."})
    assert r.status_code == 202, r.text
    r = await sure_all(hb, sid)
    assert r.json() == {"approved": 0, "left": 1}
    assert (await draft_row(hb, did))["state"] == "ready"
