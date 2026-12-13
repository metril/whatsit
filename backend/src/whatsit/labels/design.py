"""Designing a label: the AI picks, the label maker previews, a turned-down design gets one retry.

Runs inside the job queue (`Jobs._work`), so the spending limit and the pause apply. This module
imports neither `jobs` nor `drafts`: `jobs` imports it. It never calls Homebox.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from whatsit.db import Database, utcnow
from whatsit.errors import ApiError
from whatsit.labelmaker_client import LabelMaker, LabelMakerError, Rejected
from whatsit.labels.build import build_definition, kinds_for
from whatsit.labels.prompt import label_prompt
from whatsit.labels.schema import LabelChoice, LabelFacts, RenderWarning
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Tape, User

if TYPE_CHECKING:
    from whatsit.jobs import Jobs

FAILURES = {
    "refusal": "AI declined to design this label. Try different words.",
    "truncated": "AI couldn't finish this label. Try again.",
}
UNSURE = "AI couldn't design this label. Try again."
UNREACHABLE = "Can't reach the label maker. Try again."
NO_LABELMAKER = "Connect the label maker first."
NO_HOMEBOX = "Connect Homebox first: labels link to it."
NO_KIND = "The label maker has no label type for this."
CHANGED = "Changed while designing. Try again."
SAVED = "d.state = 'saved' AND d.undone_at IS NULL"
WORDS_MAX = 500
REFIT_BUDGET_S = 8.0
URL = re.compile(r"https?://\S+")
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
REMOVED = "[removed]"


@dataclass(frozen=True)
class LabelRow:
    id: str
    draft_id: str
    session_id: str
    state: str
    revision: int
    words: str | None
    choice: str | None
    definition: str | None
    preview: bytes | None
    warnings: str
    problem: str | None
    picked: bool
    printed_by: int | None
    printed_at: str | None
    created_at: str


def _row(row: Any) -> LabelRow:
    return LabelRow(**{**dict(row), "picked": bool(row["picked"])})


async def find_label(db: Database, label_id: str) -> LabelRow | None:
    row = await db.fetchone("SELECT * FROM labels WHERE id = ?", (label_id,))
    return _row(row) if row else None


async def _facts(db: Database, draft_id: str) -> tuple[LabelFacts, str] | None:
    """What a saved draft says about itself, and its group. None once it is not saved."""
    row = await db.fetchone(
        "SELECT d.id, d.group_id, d.value, d.homebox_id, d.asset_id, g.place_path FROM drafts d "
        f"JOIN photo_groups g ON g.id = d.group_id WHERE d.id = ? AND {SAVED}",
        (draft_id,),
    )
    if row is None or row["homebox_id"] is None:
        return None
    value = json.loads(row["value"])
    text = lambda key: str(value.get(key) or "")  # noqa: E731
    quantity = value.get("quantity")
    facts = LabelFacts(
        draft_id=row["id"],
        item_id=row["homebox_id"],
        asset_id=row["asset_id"],
        place_path=[str(p) for p in json.loads(row["place_path"] or "[]")],
        name=text("name"),
        description=text("description"),
        manufacturer=text("manufacturer"),
        model_number=text("model_number"),
        size=text("size"),
        quantity=quantity if isinstance(quantity, int) else 1,
    )
    return facts, row["group_id"]


def facts_of_item(item: dict) -> LabelFacts:
    """What a Homebox item says about itself, for a label tried and never kept. No place."""
    text = lambda key: str(item.get(key) or "")  # noqa: E731
    quantity = item.get("quantity")
    return LabelFacts(
        draft_id="",
        item_id=text("id"),
        asset_id=text("assetId") or None,
        place_path=[],
        name=text("name"),
        description=text("description"),
        manufacturer=text("manufacturer"),
        model_number=text("modelNumber"),
        size="",
        quantity=quantity if isinstance(quantity, int) else 1,
    )


def _tape(values) -> Tape:
    return Tape.model_validate(values.label_tape)


# -- asking for labels ----------------------------------------------------------------------------


async def want_labels(
    db: Database, jobs: "Jobs", session_id: str, user: User, *, state: Any = None
) -> list[LabelRow]:
    """A row for every saved item that has none: a design job for items Whatsit made, a `waiting`
    row (unticked, no job) for items that were there already. With `state`, rows made for another
    tape are previewed again for the current one. Returns the session's rows."""
    drafts = await db.fetchall(
        "SELECT d.id, d.group_id, d.target_id FROM drafts d "
        "LEFT JOIN photos p ON p.id = d.photo_id "
        f"WHERE d.session_id = ? AND {SAVED} AND (p.id IS NULL OR p.deleted_at IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.draft_id = d.id) "
        "ORDER BY d.created_at, d.id",
        (session_id,),
    )
    for draft in drafts:
        targeted = draft["target_id"] is not None
        made = await db.fetchone(
            "INSERT INTO labels (id, draft_id, session_id, state, picked, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (draft_id) DO NOTHING RETURNING id",
            (
                str(uuid4()),
                draft["id"],
                session_id,
                "waiting" if targeted else "designing",
                0 if targeted else 1,
                utcnow(),
            ),
        )
        if made is not None and not targeted:
            await _queue(jobs, draft["id"], draft["group_id"], 1, None, user.id)
    rows = [
        _row(r)
        for r in await db.fetchall(
            "SELECT * FROM labels WHERE session_id = ? ORDER BY created_at, id", (session_id,)
        )
    ]
    if state is not None:
        tape = _tape(state.settings.get()).model_dump()
        stale = [
            r
            for r in rows
            if r.state == "ready" and json.loads(r.definition or "{}").get("tape") != tape
        ]
        await refit_stale(state, stale, budget_s=REFIT_BUDGET_S)
        rows = [
            _row(r)
            for r in await db.fetchall(
                "SELECT * FROM labels WHERE session_id = ? ORDER BY created_at, id", (session_id,)
            )
        ]
    return rows


async def _queue(jobs, draft_id, group_id, revision, words, person_id) -> None:
    try:
        await jobs.queue_label(draft_id, group_id, revision, words, person_id)
    except ApiError:  # one is live already: it will do
        pass


async def adjust(
    db: Database, jobs: "Jobs", label: LabelRow, revision: int, words: str, user: User
) -> LabelRow:
    """A person's words about a label: design it again with them. The old preview stays until the
    new one is made. 422 without words, 409 when the label changed or is being designed."""
    text = clean_text(words, WORDS_MAX)
    if not text:
        raise ApiError(422, "no_words", "Say what to change.")
    taken = await db.fetchone(
        "UPDATE labels SET state = 'designing', words = ? WHERE id = ? AND revision = ? "
        "AND state IN ('ready', 'failed') RETURNING id",
        (text, label.id, revision),
    )
    if taken is None:
        raise ApiError(409, "busy", "Wait for this label to finish.")
    group = await db.fetchone("SELECT group_id FROM drafts WHERE id = ?", (label.draft_id,))
    try:
        await jobs.queue_label(label.draft_id, group["group_id"], revision, text, user.id)
    except BaseException:
        await db.execute(
            "UPDATE labels SET state = ?, words = ? WHERE id = ? AND revision = ?",
            (label.state, label.words, label.id, revision),
        )
        raise
    return await find_label(db, label.id) or label


async def retry(db: Database, jobs: "Jobs", label: LabelRow, revision: int, user: User) -> LabelRow:
    """Design a failed label again with the words it had. 409 when it is not failed or changed."""
    taken = await db.fetchone(
        "UPDATE labels SET state = 'designing' WHERE id = ? AND revision = ? "
        "AND state = 'failed' RETURNING id",
        (label.id, revision),
    )
    if taken is None:
        raise ApiError(409, "busy", "Wait for this label to finish.")
    await _requeue(db, jobs, label, revision, label.words, user, "failed")
    return await find_label(db, label.id) or label


async def pick(
    db: Database, jobs: "Jobs", label: LabelRow, revision: int, on: bool, user: User
) -> LabelRow:
    """Tick or untick. Ticking a `waiting` label (an item that was there already) designs it."""
    if on and label.state == "waiting":
        taken = await db.fetchone(
            "UPDATE labels SET state = 'designing', picked = 1 WHERE id = ? AND revision = ? "
            "AND state = 'waiting' RETURNING id",
            (label.id, revision),
        )
        if taken is None:
            raise ApiError(409, "changed", "This label changed. Look again.")
        await _requeue(db, jobs, label, revision, None, user, "waiting", picked=False)
    else:
        row = await db.fetchone(
            "UPDATE labels SET picked = ? WHERE id = ? AND revision = ? RETURNING id",
            (int(on), label.id, revision),
        )
        if row is None:
            raise ApiError(409, "changed", "This label changed. Look again.")
    return await find_label(db, label.id) or label


async def _requeue(db, jobs, label, revision, words, user, back, *, picked=None) -> None:
    group = await db.fetchone("SELECT group_id FROM drafts WHERE id = ?", (label.draft_id,))
    try:
        await jobs.queue_label(label.draft_id, group["group_id"], revision, words, user.id)
    except BaseException:
        await db.execute(
            "UPDATE labels SET state = ?, picked = ? WHERE id = ? AND revision = ?",
            (back, int(label.picked if picked is None else picked), label.id, revision),
        )
        raise


async def session_labels(db: Database, session_id: str) -> list[LabelRow]:
    """The session's labels in the order the items were shot."""
    rows = await db.fetchall(
        "SELECT l.* FROM labels l JOIN drafts d ON d.id = l.draft_id "
        "JOIN photo_groups g ON g.id = d.group_id WHERE l.session_id = ? "
        "ORDER BY g.created_at, d.group_id, d.position, d.created_at, d.id",
        (session_id,),
    )
    return [_row(r) for r in rows]


# -- designing ------------------------------------------------------------------------------------


SMALL_QR = "barcode_small_module"


def _bad(warnings: list[RenderWarning]) -> str | None:
    """What turns a design down. A QR code that is small for the tape only gets a note."""
    return next(
        (w.message for w in warnings if w.severity == "warning" and w.code != SMALL_QR), None
    )


def _noted(warnings: list[RenderWarning], tape: Tape) -> list[RenderWarning]:
    """The label maker's small-QR warning, in our words and for this tape."""
    note = f"The QR code may be hard to scan on {tape.width_mm:g} mm tape."
    return [w.model_copy(update={"message": note}) if w.code == SMALL_QR else w for w in warnings]


def scrub(text: str, facts: LabelFacts, homebox_url: str) -> str:
    """The label maker's words with every link and id taken out, before the AI sees them."""
    text = URL.sub(REMOVED, text)
    base = homebox_url.rstrip("/")
    secrets = [base, base.split("://", 1)[-1], facts.item_id, facts.asset_id or ""]
    for secret in sorted((x for x in secrets if x), key=len, reverse=True):
        text = text.replace(secret, REMOVED)
    return UUID.sub(REMOVED, text)


def _couldnt_fit(message: str) -> str:
    why = message.strip().rstrip(".")
    return f"The label maker couldn't fit this label: {why}. Try different words."


def _make(choice: LabelChoice, facts: LabelFacts, kinds: list, tape: Tape, url: str) -> dict:
    """A kind the label maker does not offer is swapped for the first one it does."""
    if choice.kind not in kinds:
        choice = choice.model_copy(update={"kind": kinds[0]})
    return build_definition(choice, facts, tape, url)


async def _setup(state) -> tuple[LabelMaker, Tape, str] | str:
    """The label maker, tape and Homebox address, or what to tell the person."""
    values = state.settings.get()
    if not values.labelmaker_url or not values.labelmaker_key:
        return NO_LABELMAKER
    if not values.homebox_url:
        return NO_HOMEBOX
    return (
        LabelMaker(values.labelmaker_url, values.labelmaker_key),
        _tape(values),
        values.homebox_url,
    )


async def _keep(db, label_id, revision, prior, choice, definition, preview, warnings) -> bool:
    row = await db.fetchone(
        "UPDATE labels SET state = 'ready', choice = ?, definition = ?, preview = ?, "
        "warnings = ?, problem = NULL, revision = revision + 1 "
        "WHERE id = ? AND revision = ? AND state = ? AND EXISTS "
        f"(SELECT 1 FROM drafts d WHERE d.id = labels.draft_id AND {SAVED}) RETURNING id",
        (
            json.dumps(choice.model_dump()),
            json.dumps(definition),
            preview.png,
            json.dumps([w.model_dump() for w in warnings]),
            label_id,
            revision,
            prior,
        ),
    )
    return row is not None


async def design(state, job: Any) -> tuple[str, str | None]:
    """The job's work: (how the job ends, what to tell the person). `AiError` and `Paused` are
    for the caller. The label changes only when its revision is still the job's."""
    db = state.db
    label = await db.fetchone("SELECT * FROM labels WHERE draft_id = ?", (job["draft_id"],))
    found = await _facts(db, job["draft_id"])
    if label is None or found is None:
        return "superseded", None  # undone or gone: its row went with it
    if label["revision"] != job["draft_rev"]:
        return "superseded", CHANGED  # a newer row or change: say so, never leave it designing
    facts, group_id = found
    setup = await _setup(state)
    if isinstance(setup, str):
        return "failed", setup
    lm, tape, url = setup
    try:
        kinds = kinds_for(facts, await lm.types())
    except LabelMakerError:
        return "failed", UNREACHABLE
    if not kinds:
        return "failed", NO_KIND
    problem = told = None  # what the label maker said; and what the AI may see of it
    for _ in range(2):
        prompt = label_prompt(
            facts, kinds, tape, job["words"], told, text=state.ai.instructions("label")
        )
        got = await state.ai.generate(
            "label", [], prompt, LabelChoice, person_id=job["person_id"], group_id=group_id
        )
        choice = got.value
        definition = _make(choice, facts, kinds, tape, url)
        try:
            preview = await lm.preview(definition)
        except Rejected as exc:
            problem = exc.message
            told = scrub(problem, facts, url)
            continue
        except LabelMakerError:
            await db.execute(
                "UPDATE labels SET choice = ? WHERE id = ? AND revision = ?",
                (json.dumps(choice.model_dump()), label["id"], label["revision"]),
            )
            return "failed", UNREACHABLE
        problem = _bad(preview.warnings)
        if problem is not None:
            told = scrub(problem, facts, url)
            continue
        kept = await _keep(
            db, label["id"], label["revision"], "designing", choice, definition, preview,
            _noted(preview.warnings, tape),
        )  # fmt: skip
        # not kept: the row is gone or newer (undone and saved again); fail whatever is designing
        return ("done", None) if kept else ("superseded", CHANGED)
    return "failed", _couldnt_fit(problem or "")


async def refit_stale(state, rows: list[LabelRow], *, budget_s: float = REFIT_BUDGET_S) -> None:
    """Fit stale labels to the current tape within a time budget: one look at the label types, each
    call held to the time left, and no more once the label maker fails to answer. Labels not
    reached stay stale (print refuses them) and the next open goes on."""
    if not rows:
        return
    end = time.monotonic() + budget_s
    setup = await _setup(state)
    if isinstance(setup, str):
        for row in rows:
            await refit(state, row)
        return
    lm = setup[0]
    try:
        async with asyncio.timeout(budget_s):
            offered = await lm.types(timeout=budget_s)
    except (LabelMakerError, TimeoutError):
        return
    for row in rows:
        left = end - time.monotonic()
        if left <= 0:
            return
        try:
            async with asyncio.timeout(left):
                if not await refit(state, row, offered=offered, timeout=left):
                    return
        except TimeoutError:
            return


async def refit(
    state, label: LabelRow, *, offered: set[str] | None = None, timeout: float | None = None
) -> bool:
    """The stored choice on the current tape. No AI. False when the label maker did not answer."""
    db = state.db
    found = await _facts(db, label.draft_id)
    if found is None or label.choice is None:
        return True
    facts, _ = found
    setup = await _setup(state)
    if isinstance(setup, str):
        await _fail(db, label, setup)
        return True
    lm, tape, url = setup
    choice = LabelChoice.model_validate_json(label.choice)
    try:
        kinds = kinds_for(facts, await lm.types(timeout=timeout) if offered is None else offered)
        if not kinds:
            await _fail(db, label, NO_KIND)
            return True
        definition = _make(choice, facts, kinds, tape, url)
        preview = await lm.preview(definition, timeout=timeout)
    except LabelMakerError:
        return False  # stays as it was: stale, and a free refit works again once it answers
    except Rejected as exc:
        await _fail(db, label, _couldnt_fit(exc.message))
        return True
    bad = _bad(preview.warnings)
    if bad is not None:
        await _fail(db, label, _couldnt_fit(bad))
        return True
    await _keep(
        db,
        label.id,
        label.revision,
        label.state,
        choice,
        definition,
        preview,
        _noted(preview.warnings, tape),
    )
    return True


async def _fail(db: Database, label: LabelRow, problem: str) -> None:
    await db.execute(
        "UPDATE labels SET state = 'failed', problem = ? WHERE id = ? AND revision = ?",
        (problem, label.id, label.revision),
    )
