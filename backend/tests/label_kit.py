"""Helpers for tests of the labels routes: a label maker, an AI, and saved items to label."""

import json
from datetime import UTC, datetime

from fake_ai import label_reply
from fake_labelmaker import LM, PNG, FakeLabelMaker
from jobs_kit import Clock, Fake
from shoot import make_group, new_id

from whatsit.db import utcnow
from whatsit.jobs import Jobs

KEY = "lm_test"


async def connect_labelmaker(hb) -> FakeLabelMaker:
    lm = FakeLabelMaker(hb.fake.mock, key=KEY)
    await hb.app.state.settings.update({"labelmaker_url": LM, "labelmaker_key": KEY})
    return lm


async def own_jobs(hb, *plan) -> tuple[Jobs, Fake]:
    """Take the worker over: a fake clock and a fake AI, and no loop of its own."""
    app = hb.app
    await app.state.jobs.stop()
    await app.state.settings.update({"ai_send_tags": False})
    provider = Fake(*(plan or [label_reply()]))
    jobs = Jobs(app.state, clock=Clock(datetime.now(UTC)), rng=lambda: 0.5)
    app.state.jobs = jobs
    app.state.pictures.on_ready[:] = [jobs.on_photo_ready]
    app.state.ai._provider_for = lambda values: provider
    return jobs, provider


async def saved_item(hb, sid, name="Hammer", *, target=None, undone=False, created=None) -> str:
    """A saved draft in a group of its own: its draft id."""
    gid = await make_group(hb.client, sid)
    did = new_id()
    value = {"name": name, "description": "Steel head.", "quantity": 1}
    now = utcnow()
    await hb.app.state.db.execute(
        "INSERT INTO drafts (id, session_id, group_id, position, value, state, homebox_id, "
        "asset_id, target_id, saved_at, undone_at, created_at) "
        "VALUES (?, ?, ?, 0, ?, 'saved', ?, '000-001', ?, ?, ?, ?)",
        (did, sid, gid, json.dumps(value), f"item-{did}", target, now,
         now if undone else None, created or now),
    )  # fmt: skip
    return did


async def ready_label(db, did, sid, *, tape=None) -> str:
    """A designed label for a draft, as the designer leaves it."""
    lid = new_id()
    tape = tape or {"width_mm": 12.0, "family": "tze"}
    choice = {"kind": "name_qr", "name": "Hammer", "line": "", "show_place": False,
              "show_qr": True, "bold": False}  # fmt: skip
    params = {"name": "Hammer", "path": "", "qr_data": "x", "show_qr": True}
    definition = {"type": "homebox_location", "tape": tape, "params": params}
    await db.execute(
        "INSERT INTO labels (id, draft_id, session_id, state, revision, choice, definition, "
        "preview, created_at) VALUES (?, ?, ?, 'ready', 1, ?, ?, ?, ?)",
        (lid, did, sid, json.dumps(choice), json.dumps(definition), PNG, utcnow()),
    )
    return lid
