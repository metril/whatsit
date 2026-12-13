"""Matching one document: its text and a shortlist of items go to the AI, which says which item
each line is. Reads only: nothing here writes to Homebox, and it imports nothing from saving.

The AI's words are checked against the schema, and an item ref that is not on the shortlist is
dropped: that line is then unmatched."""

import json
import logging
import uuid
from calendar import monthrange
from datetime import date
from typing import Any

from whatsit.ai.types import AiError
from whatsit.documents.prompt import match_prompt
from whatsit.documents.schema import DocField, MatchResult
from whatsit.documents.shortlist import Candidate, shortlist
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxClient, HomeboxError
from whatsit.paperless_client import (
    REFUSED,
    Paperless,
    PaperlessError,
    PaperlessGone,
    PaperlessRefused,
)
from whatsit.recognise.rules import clean_text
from whatsit.spending import Paused
from whatsit.users import get_user

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
FAILED = "AI couldn't read this document. Try again."
UNREAD = "Paperless couldn't give this document. Try again."
# The AI could not be asked, or says "later": no attempt is counted.
WAITS = ("auth", "credit", "rate_limit", "connection", "unsupported")


async def match_receipt(
    state: Any, receipt_id: str, *, newest: dict[tuple[int, str], list[dict]] | None = None
) -> None:
    """queued -> matching -> ready | nothing | failed, or back to queued when it must wait.
    `newest` holds each person's newest items per collection, fetched once for a whole round."""
    db = state.db
    if state.jobs.gate() is not None:
        return
    claimed = await db.fetchall(
        "UPDATE receipts SET state = 'matching' WHERE id = ? AND state = 'queued' "
        "RETURNING user_id, collection_id, doc_id",
        (receipt_id,),
    )
    if not claimed:
        return
    user_id, collection, doc_id = (claimed[0][k] for k in ("user_id", "collection_id", "doc_id"))
    try:
        await _match(state, receipt_id, user_id, collection, doc_id, newest)
    except BaseException:  # cancelled, or a bug: the document is tried again later
        await _release(db, receipt_id)
        raise


async def _release(
    db: Any, receipt_id: str, *, attempt: bool = False, now: bool = False, problem: str = FAILED
) -> None:
    """Back to queued. `attempt` counts one try, and the third fails it; `now` fails it at once."""
    await db.execute(
        "UPDATE receipts SET attempts = attempts + ?, "
        "state = CASE WHEN ? OR attempts + ? >= ? THEN 'failed' ELSE 'queued' END, "
        "problem = CASE WHEN ? OR attempts + ? >= ? THEN ? ELSE problem END "
        "WHERE id = ? AND state = 'matching'",
        (int(attempt), int(now), int(attempt), MAX_ATTEMPTS,
         int(now), int(attempt), MAX_ATTEMPTS, problem, receipt_id),
    )  # fmt: skip


async def _match(state: Any, rid: str, user_id: int, collection: str, doc_id: int, newest) -> None:
    db = state.db
    row = await db.fetchone("SELECT paperless_token AS token FROM users WHERE id = ?", (user_id,))
    url = state.settings.get().paperless_url
    if row is None or row["token"] is None or not url:
        return await _release(db, rid)
    try:
        doc = await Paperless(url, state.box.decrypt(row["token"])).document(doc_id)
    except PaperlessRefused:
        await db.execute(
            "UPDATE document_choices SET problem = ? WHERE user_id = ?", (REFUSED, user_id)
        )
        return await _release(db, rid)
    except PaperlessGone:
        return await _release(db, rid, attempt=True, problem=UNREAD)
    except PaperlessError:
        return await _release(db, rid)  # unreachable or unwell: a wait, not a failure
    if not await _chosen(db, user_id, collection, doc):
        await db.execute("DELETE FROM receipts WHERE id = ? AND state = 'matching'", (rid,))
        return
    try:
        user = await get_user(db, user_id)
        if user is None:
            return await _release(db, rid)
        await state.memberships.require(user, collection)
        client = await state.memberships.client(user, collection)
        candidates = await _shortlist(client, doc, user_id, collection, newest)
    except (ApiError, HomeboxError) as exc:
        log.info("A document could not be matched yet: %s", type(exc).__name__)
        return await _release(db, rid)
    try:
        got = await state.ai.generate(
            "match", [], match_prompt(doc, candidates), MatchResult,
            person_id=user_id, group_id=None,
        )  # fmt: skip
    except Paused:
        return await _release(db, rid)
    except AiError as exc:
        if exc.kind in WAITS:
            return await _release(db, rid)
        return await _release(db, rid, attempt=True, now=exc.kind == "invalid_response")
    await _store(db, rid, got.value, candidates)


async def _shortlist(client: HomeboxClient, doc, user_id, collection, newest) -> list[Candidate]:
    if newest is None:
        return await shortlist(client, doc)
    key = (user_id, collection)
    if key not in newest:
        newest[key] = await client.newest_items(100)
    return await shortlist(client, doc, newest=newest[key])


async def _store(db: Any, rid: str, result: MatchResult, candidates: list[Candidate]) -> None:
    by_ref = {c.ref: c for c in candidates}
    lines, kept = [], []
    for position, line in enumerate(result.lines):
        found = by_ref.get(line.item) if line.item is not None else None
        text = clean_text(line.text, 200) or "(no text)"
        kept.append(
            line.model_copy(update={"text": text, "item": found.item_id if found else None})
        )
        lines.append((position, text, line, found))
    matched = any(found for *_, found in lines)
    stored = result.model_copy(update={"lines": kept})
    stored = stored.model_copy(update={
        "vendor": clean_text(result.vendor, 120) or None if result.vendor else None,
        "warranty_details": clean_text(result.warranty_details, 200) or None
        if result.warranty_details else None,
    })  # fmt: skip
    still = "EXISTS (SELECT 1 FROM receipts WHERE id = ? AND state = 'matching')"
    statements: list[tuple[str, tuple[Any, ...]]] = [
        ("DELETE FROM receipt_lines WHERE receipt_id = ? AND " + still, (rid, rid))
    ]
    for position, text, line, found in lines:
        statements.append(
            (
                "INSERT INTO receipt_lines (id, receipt_id, position, text, quantity, unit_price, "
                f"item_id, item_name, reason) SELECT ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE {still}",
                (
                    uuid.uuid4().hex, rid, position, text, line.quantity, line.unit_price,
                    found.item_id if found else None, found.name if found else None,
                    clean_text(line.reason, 200), rid,
                ),
            )
        )  # fmt: skip
    statements.append(  # last: it changes what `still` looks at
        (
            "UPDATE receipts SET state = ?, result = ?, problem = NULL WHERE id = ? "
            "AND state = 'matching'",
            ("ready" if matched else "nothing", stored.model_dump_json(), rid),
        )
    )
    await db.execute_atomic(statements)


# -- what the document proposes for an item ----------------------------------------------------


async def _chosen(db: Any, user_id: int, collection: str, doc: Any) -> bool:
    """Does the document still have a tag or type the person chose now, in this collection?"""
    row = await db.fetchone(
        "SELECT collection_id, tag_ids, type_ids FROM document_choices "
        "WHERE user_id = ? AND problem IS NULL",
        (user_id,),
    )
    if row is None or row["collection_id"] != collection:
        return False
    return bool(
        set(json.loads(row["tag_ids"])) & set(doc.tags)
        or (doc.document_type is not None and doc.document_type in json.loads(row["type_ids"]))
    )


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def add_months(start: date, months: int) -> date:
    index = start.year * 12 + start.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def proposals(
    result: MatchResult,
    doc_created: str | None,
    sender: str | None,
    unit_price: float | None = None,
) -> dict[DocField, str]:
    """What to fill in. The date is the AI's, else the document's; the end of the warranty is
    worked out here, never by the AI. Only fields with a value are listed."""
    out: dict[DocField, str] = {}
    bought = result.purchase_date or _day(doc_created)
    if bought is not None:
        out["purchase_date"] = bought.isoformat()
    if vendor := (result.vendor or sender or "").strip():
        out["purchase_from"] = vendor
    if unit_price is not None:
        out["purchase_price"] = f"{unit_price:.2f}".rstrip("0").rstrip(".") or "0"
    if bought is not None and result.warranty_months:
        out["warranty_expires"] = add_months(bought, result.warranty_months).isoformat()
    if result.warranty_details and result.warranty_details.strip():
        out["warranty_details"] = result.warranty_details.strip()
    return out
