"""A proposal from chat becomes a tidy the person reviews: origin 'chat', every item `ready`.

Nothing here reaches Homebox beyond reading each item once more. Approve and undo are tidy's own,
and nothing is ticked: every suggestion is unsure, so "tick all sure" never takes one. Refs are
checked against what this message read, and tidy's own clean-up drops what was not offered."""

import json
import sqlite3
import uuid
from typing import Any

from whatsit.chat.schema import MAX_CHANGES, Change, Ledger, ProposalOut
from whatsit.db import utcnow
from whatsit.homebox_client import HomeboxError, HomeboxNotFound, is_place
from whatsit.recognise.rules import clean_text
from whatsit.saving import snapshot
from whatsit.schemas import Proposal, User
from whatsit.tidy.prompt import Flat
from whatsit.tidy.schema import OPEN_STATES, REASON_CHARS, Said, TidyResult
from whatsit.tidy.suggest import clean
from whatsit.tidy.view import tidy_view


def _said(value: str | None, reason: str) -> Said | None:
    text = clean_text(value or "", 1000)
    return Said(value=text, reason=reason, sure=False) if text else None


def _result(change: Change, reason: str) -> TidyResult:
    return TidyResult(
        name=_said(change.name, reason),
        description=_said(change.description, reason),
        manufacturer=_said(change.manufacturer, reason),
        model_number=_said(change.model_number, reason),
        notes=_said(change.notes, reason),
        tags=change.tags,
        tags_sure=False,
        new_tags=change.new_tags,
        place=change.place,
        place_reason=reason,
    )


async def propose(
    state: Any, user: User, chat: Any, out: ProposalOut, ledger: Ledger, question: str
) -> tuple[Proposal | None, list[str]]:
    """The changes stored as a tidy for this person (None when nothing is left of them), and the
    names of items left out because they are already open in another tidy."""
    cid = chat["collection_id"]
    reason = clean_text(out.reason, REASON_CHARS)
    flats = [Flat(ref, p.id, [p.name]) for ref, p in ledger.places.items()]
    tags = list(ledger.tags.values()) or None
    marks = ",".join("?" * len(OPEN_STATES))
    open_ids = {
        r["item_id"]
        for r in await state.db.fetchall(
            f"SELECT item_id FROM tidy_items WHERE user_id = ? AND collection_id = ? "
            f"AND state IN ({marks})",
            (user.id, cid, *OPEN_STATES),
        )
    }
    client = await state.memberships.client(user, cid)
    rows: list[tuple[str, str, str, dict, dict]] = []
    skipped: list[str] = []
    seen_refs: set[str] = set()
    for change in out.items:
        row = ledger.items.get(change.ref)
        if row is None or change.ref in seen_refs or len(rows) >= MAX_CHANGES:
            continue
        seen_refs.add(change.ref)
        try:
            item = await client.item(row["id"])
        except HomeboxNotFound:
            continue
        except HomeboxError as exc:
            raise await state.memberships.translate(user, cid, exc) from None
        if item.get("archived") or is_place(item):
            continue
        result = clean(_result(change, reason), item, tags, flats, False, also=question)
        if not (result["fields"] or result["tags"] or result["place"]):
            continue
        name = clean_text(str(item.get("name") or ""), 255)
        if row["id"] in open_ids:
            skipped.append(name)
            continue
        rows.append((str(uuid.uuid4()), row["id"], name, result, snapshot(item)))
    if not rows:
        return None, skipped
    tid, now = str(uuid.uuid4()), utcnow()

    try:
        await state.db.execute_atomic(
            [
                (
                    "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, "
                    "touched_at, origin, chat_id) VALUES (?, ?, ?, 0, ?, ?, ?, 'chat', ?)",
                    (
                        tid,
                        user.id,
                        cid,
                        int(any(r[3]["place"] for r in rows)),
                        now,
                        now,
                        chat["id"],
                    ),
                ),
                *(
                    (
                        "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, "
                        "name, position, state, result, seen) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)",
                        (
                            rid,
                            tid,
                            user.id,
                            cid,
                            item_id,
                            name,
                            i,
                            json.dumps(res),
                            json.dumps(seen),
                        ),
                    )
                    for i, (rid, item_id, name, res, seen) in enumerate(rows)
                ),
            ]
        )
    except sqlite3.IntegrityError:  # an item was opened elsewhere meanwhile: nothing is stored
        return None, skipped
    shown = await tidy_view(state, user, tid)
    return Proposal(tidy_id=tid, items=shown.items, skipped=skipped), skipped
