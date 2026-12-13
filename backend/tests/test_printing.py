"""Printing: in the order shot, in batches of 100, once per press, and only when asked."""

import ast
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from conftest import connect_other
from label_kit import connect_labelmaker, ready_label, saved_item
from pictures import jpeg
from shoot import new_id, put_photo, start

from whatsit.db import utcnow

SRC = Path(__file__).parent.parent / "src" / "whatsit"


async def name_label(hb, did, sid, name) -> str:
    lid = await ready_label(hb.app.state.db, did, sid)
    row = await hb.app.state.db.fetchone("SELECT definition FROM labels WHERE id = ?", (lid,))
    definition = json.loads(row["definition"])
    definition["params"]["name"] = name
    await hb.app.state.db.execute(
        "UPDATE labels SET definition = ? WHERE id = ?", (json.dumps(definition), lid)
    )
    return lid


async def many(hb, sid, count) -> list[str]:
    """`count` ready labels for drafts of one group, in shot order (position 0..count-1)."""
    db = hb.app.state.db
    did = await saved_item(hb, sid, "first")
    row = await db.fetchone("SELECT group_id FROM drafts WHERE id = ?", (did,))
    out = [await name_label(hb, did, sid, "n000")]
    for i in range(1, count):
        d = new_id()
        await db.execute(
            "INSERT INTO drafts (id, session_id, group_id, position, value, state, homebox_id, "
            "saved_at, created_at) VALUES (?, ?, ?, ?, ?, 'saved', ?, ?, ?)",
            (d, sid, row["group_id"], i, json.dumps({"name": f"n{i:03}"}), f"item-{d}",
             utcnow(), utcnow()),
        )  # fmt: skip
        out.append(await name_label(hb, d, sid, f"n{i:03}"))
    return out


async def press(hb, sid, request_id=None):
    return await hb.client.post(
        f"/api/v1/sessions/{sid}/prints", json={"request_id": request_id or new_id()}
    )


async def poll(hb, prid, times=6) -> dict:
    for _ in range(times):
        r = await hb.client.get(f"/api/v1/prints/{prid}")
        assert r.status_code == 200, r.text
        if r.json()["state"] in ("done", "failed"):
            break
    return r.json()


def sent(lm) -> list[list[str]]:
    return [[x["params"]["name"] for x in body["labels"]] for body in lm.prints]


async def test_prints_in_shot_order_not_save_order(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    first = await saved_item(hb, sid, "A")
    second = await saved_item(hb, sid, "B")
    third = await saved_item(hb, sid, "C")
    # saved and designed in the opposite order to the one they were shot in
    for did, name in ((third, "C"), (second, "B"), (first, "A")):
        await name_label(hb, did, sid, name)
        await hb.app.state.db.execute(
            "UPDATE drafts SET saved_at = ? WHERE id = ?", (utcnow(), did)
        )
    r = await press(hb, sid)
    assert r.status_code == 202, r.text
    assert sent(lm) == [["A", "B", "C"]]


async def test_prints_exactly_the_previewed_definitions(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid, "A")
    lid = await name_label(hb, did, sid, "A")
    row = await hb.app.state.db.fetchone("SELECT definition FROM labels WHERE id = ?", (lid,))
    await press(hb, sid)
    assert lm.prints[0]["labels"] == [json.loads(row["definition"])]
    assert lm.previews == []  # nothing was designed again


async def test_nothing_prints_without_the_route(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    did = await saved_item(hb, sid, "A")
    await name_label(hb, did, sid, "A")
    for path in ("/labels", "/items"):
        await hb.client.get(f"/api/v1/sessions/{sid}{path}")
    await hb.client.post(f"/api/v1/sessions/{sid}/labels", json={})
    assert lm.prints == []
    calls = {}
    importers = set()
    from_printing: dict[str, set[str]] = {}
    for file in SRC.rglob("*.py"):
        tree = ast.parse(file.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for inner in ast.walk(node):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "print"
                    ):
                        calls.setdefault(file.name, set()).add(node.name)
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
                if "whatsit.labels.printing" in names:
                    importers.add(file.name)
                if node.module == "whatsit.labels.printing":
                    from_printing.setdefault(file.name, set()).update(a.name for a in node.names)
    calls.pop("labelmaker_client.py", None)  # the client's own method is not a call
    assert calls == {"printing.py": {"_send"}}
    # main.py only starts the mover; the mover only calls `refresh` (never print_labels or _send)
    assert importers == {"routes_labels.py", "main.py"}
    assert from_printing["main.py"] == {"PrintMover"}
    mover = next(
        n
        for n in ast.walk(ast.parse((SRC / "labels" / "printing.py").read_text()))
        if isinstance(n, ast.ClassDef) and n.name == "PrintMover"
    )
    called = {
        c.func.id
        for c in ast.walk(mover)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
    }
    assert not called & {"print_labels", "_send", "_start", "_claim"}
    assert "refresh" in called


async def test_same_request_id_prints_once(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    again = new_id()
    one = await press(hb, sid, again)
    two = await press(hb, sid, again)
    assert one.status_code == 202 and two.status_code in (200, 202)
    assert one.json()["id"] == two.json()["id"]
    assert len(lm.prints) == 1
    other = await start(hb.client, hb.collection)
    r = await press(hb, other, again)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "printing")


async def test_second_print_while_running_409(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    assert (await press(hb, sid)).status_code == 202
    r = await press(hb, sid)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "printing")
    assert len(lm.prints) == 1
    lm.states[:] = ["done"]
    done = await poll(
        hb, (await hb.client.get(f"/api/v1/sessions/{sid}/labels")).json()["prints"][0]["id"]
    )
    assert done["state"] == "done"
    assert (await press(hb, sid)).status_code == 202  # the next one is fine


async def test_150_labels_in_two_ordered_jobs(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await many(hb, sid, 150)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    assert r.status_code == 202
    assert [len(c) for c in sent(lm)] == [100]
    assert sent(lm)[0] == [f"n{i:03}" for i in range(100)]
    done = await poll(hb, r.json()["id"])
    assert done["state"] == "done" and len(done["printed_ids"]) == 150
    assert [len(c) for c in sent(lm)] == [100, 50]
    assert sent(lm)[1] == [f"n{i:03}" for i in range(100, 150)]


async def test_chunk_is_sent_once_when_two_poll(hb):
    import asyncio

    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await many(hb, sid, 150)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    await asyncio.gather(*(hb.client.get(f"/api/v1/prints/{r.json()['id']}") for _ in range(5)))
    assert [len(c) for c in sent(lm)] == [100, 50]


async def test_partial_print_marks_only_printed(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    ids = await many(hb, sid, 150)
    lm.states[:] = ["done", "failed"]
    r = await press(hb, sid)
    done = await poll(hb, r.json()["id"])
    assert done["state"] == "failed" and done["problem"]
    assert done["printed_ids"] == ids[:100]
    body = (await hb.client.get(f"/api/v1/sessions/{sid}/labels")).json()
    marked = [x["id"] for x in body["labels"] if x["printed"]]
    assert marked == ids[:100]
    assert len(lm.prints) == 2


async def test_failed_after_sent_is_never_sent_again(hb):
    import httpx

    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    lm.forced = httpx.ReadTimeout("slow")
    again = new_id()
    r = await press(hb, sid, again)
    assert r.status_code == 202 and r.json()["state"] == "failed"
    assert "may have printed" in r.json()["problem"]
    lm.forced = None
    assert (await press(hb, sid, again)).json()["state"] == "failed"
    assert (await hb.client.get(f"/api/v1/prints/{r.json()['id']}")).json()["state"] == "failed"
    assert lm.prints == []
    assert all(
        x["printed"] is None
        for x in (await hb.client.get(f"/api/v1/sessions/{sid}/labels")).json()["labels"]
    )


async def test_undone_item_is_not_printed(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    gone = await saved_item(hb, sid, "B")
    await name_label(hb, gone, sid, "B")
    await hb.app.state.db.execute("UPDATE drafts SET undone_at = ? WHERE id = ?", (utcnow(), gone))
    await press(hb, sid)
    assert sent(lm) == [["A"]]


async def test_label_of_a_deleted_photo_is_not_printed(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    db = hb.app.state.db
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    hidden = await saved_item(hb, sid, "B")
    await name_label(hb, hidden, sid, "B")
    group = (await db.fetchone("SELECT group_id FROM drafts WHERE id = ?", (hidden,)))["group_id"]
    pid = (await put_photo(hb.client, sid, group, jpeg())).pid
    await db.execute("UPDATE drafts SET photo_id = ? WHERE id = ?", (pid, hidden))
    await db.execute("UPDATE photos SET deleted_at = ? WHERE id = ?", (utcnow(), pid))
    await press(hb, sid)
    assert sent(lm) == [["A"]]


async def test_nothing_chosen_is_refused(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    lid = await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    await hb.app.state.db.execute("UPDATE labels SET picked = 0 WHERE id = ?", (lid,))
    r = await press(hb, sid)
    assert r.status_code == 422 and lm.prints == []


async def test_stale_tape_is_refused(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    await hb.app.state.settings.update({"label_tape": {"width_mm": 24.0, "family": "tze"}})
    r = await press(hb, sid)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "stale")
    assert lm.prints == []


async def test_records_who_pressed_print(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    lid = await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    lm.states[:] = ["done"]
    db = hb.app.state.db
    me = dict(await db.fetchone("SELECT id, name FROM users ORDER BY id LIMIT 1"))
    r = await press(hb, sid)
    assert r.json()["by"] == me["name"]
    hb.fake.keys["bea-key-0002"] = [{"id": hb.collection, "name": "Home"}]
    other, user = await connect_other(hb, "bea-key-0002")
    got = await other.get(f"/api/v1/prints/{r.json()['id']}")  # someone else polls
    assert got.status_code == 200 and got.json()["state"] == "done", got.text
    row = await db.fetchone("SELECT printed_by, printed_at FROM labels WHERE id = ?", (lid,))
    assert row["printed_by"] == me["id"] != user.id and row["printed_at"]
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}/labels")).json()["labels"][0]
    assert shown["printed"]["by"] == me["name"]
    await other.aclose()


async def test_label_maker_off_prints_nothing(hb):
    sid = await start(hb.client, hb.collection)
    r = await press(hb, sid)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "labelmaker_off")


async def _stuck(hb, sid, seconds_ago):
    """A print whose first batch was claimed and never recorded: the sender died."""
    lm = await connect_labelmaker(hb)
    await name_label(hb, await saved_item(hb, sid, "A"), sid, "A")
    lm.states[:] = ["done"]
    prid = new_id()
    db = hb.app.state.db
    lid = (await db.fetchone("SELECT id FROM labels WHERE session_id = ?", (sid,)))["id"]
    user = (await db.fetchone("SELECT id FROM users ORDER BY id LIMIT 1"))["id"]
    then = (datetime.now(UTC) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    await db.execute(
        "INSERT INTO prints (id, session_id, by_user, request_id, label_ids, definitions, "
        "lm_jobs, next_chunk, claimed_at, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, '[]', '[]', 1, ?, 'sending', ?)",
        (prid, sid, user, new_id(), json.dumps([lid]), then, then),
    )
    return lm, prid


async def test_old_claim_is_released_without_printing(hb):
    sid = await start(hb.client, hb.collection)
    lm, prid = await _stuck(hb, sid, 600)
    r = await hb.client.get(f"/api/v1/prints/{prid}")
    assert r.json()["state"] == "failed" and "may have printed" in r.json()["problem"]
    assert r.json()["printed_ids"] == [] and lm.prints == []
    assert (await press(hb, sid)).status_code == 202  # the session is free again
    assert len(lm.prints) == 1


async def test_press_releases_an_old_claim_when_nobody_polls(hb):
    sid = await start(hb.client, hb.collection)
    lm, prid = await _stuck(hb, sid, 600)
    assert (await press(hb, sid)).status_code == 202
    assert (await hb.client.get(f"/api/v1/prints/{prid}")).json()["state"] == "failed"
    assert len(lm.prints) == 1  # only the new press printed


async def test_print_never_claimed_is_released_as_not_started(hb):
    sid = await start(hb.client, hb.collection)
    lm, prid = await _stuck(hb, sid, 600)
    await hb.app.state.db.execute("UPDATE prints SET next_chunk = 0 WHERE id = ?", (prid,))
    r = await hb.client.get(f"/api/v1/prints/{prid}")
    assert r.json()["state"] == "failed" and "may have printed" not in r.json()["problem"]
    assert "didn't start" in r.json()["problem"] and lm.prints == []
    assert (await press(hb, sid)).status_code == 202  # the session is free again


async def test_fresh_claim_is_left_alone(hb):
    sid = await start(hb.client, hb.collection)
    lm, prid = await _stuck(hb, sid, 5)
    r = await hb.client.get(f"/api/v1/prints/{prid}")
    assert r.json()["state"] == "sending" and lm.prints == []
    assert (await press(hb, sid)).status_code == 409


async def test_later_chunk_sends_the_design_pressed(hb):
    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    ids = await many(hb, sid, 101)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    await hb.app.state.db.execute(
        "UPDATE labels SET definition = replace(definition, 'n100', 'changed') WHERE id = ?",
        (ids[100],),
    )
    await poll(hb, r.json()["id"])
    assert sent(lm)[1] == ["n100"]


async def test_long_print_moves_on_without_polling(hb):
    from whatsit.labels.printing import PrintMover

    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await many(hb, sid, 150)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    mover = PrintMover(hb.app.state, every_s=60)
    await mover.tick()
    assert [len(c) for c in sent(lm)] == [100, 50]
    await mover.tick()
    row = await hb.app.state.db.fetchone("SELECT state FROM prints WHERE id = ?", (r.json()["id"],))
    assert row["state"] == "done"
    await mover.tick()
    assert [len(c) for c in sent(lm)] == [100, 50]


async def test_mover_and_poll_send_next_batch_once(hb):
    import asyncio

    from whatsit.labels.printing import PrintMover, refresh

    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await many(hb, sid, 150)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    mover = PrintMover(hb.app.state, every_s=60)
    await asyncio.gather(mover.tick(), refresh(hb.app.state, r.json()["id"]))
    assert [len(c) for c in sent(lm)] == [100, 50]


async def test_app_startup_runs_the_print_mover(hb, make_client):
    import asyncio

    lm = await connect_labelmaker(hb)
    sid = await start(hb.client, hb.collection)
    await many(hb, sid, 150)
    lm.states[:] = ["done"]
    r = await press(hb, sid)
    assert [len(c) for c in sent(lm)] == [100]
    app, _ = await make_client(print_mover_s=0.05)  # a restart, with the mover on
    for _ in range(100):
        row = await app.state.db.fetchone(
            "SELECT state FROM prints WHERE id = ?", (r.json()["id"],)
        )
        if row["state"] == "done":
            break
        await asyncio.sleep(0.05)
    assert row["state"] == "done" and [len(c) for c in sent(lm)] == [100, 50]


async def test_test_apps_run_no_print_mover(hb):
    assert hb.app.state.print_mover._loop is None
