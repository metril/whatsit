"""Labels for a session's saved items: list, make, adjust, retry, preview, tick, tapes.

Anyone in the session's collection may use them; the label maker key is read here only to talk to
the label maker and is never part of an answer.
"""

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response

from whatsit.auth import AdminUser, CurrentUser
from whatsit.crops import crop_of
from whatsit.errors import ApiError
from whatsit.labelmaker_client import LabelMaker, LabelMakerError
from whatsit.labels import design
from whatsit.labels.assets import fill_asset_ids
from whatsit.labels.design import LabelRow, find_label, session_labels, want_labels
from whatsit.labels.printing import PrintMover as PrintMover  # main starts it from here
from whatsit.labels.printing import as_print, print_labels, refresh
from whatsit.schemas import (
    AdjustIn,
    Label,
    LabelsOut,
    PickIn,
    Print,
    Printed,
    PrintIn,
    RevisionIn,
    Tape,
)
from whatsit.sessions import NOT_FOUND, DraftRow, SessionRow, find_draft, require_session

router = APIRouter(prefix="/api/v1")

LABELMAKER_OFF = ApiError(503, "labelmaker_off", "Ask an admin to connect the label maker.")
KINDS = {"homebox_asset": "id_tag", "homebox_location": "name_qr", "text": "text"}


def _ready(request: Request) -> bool:
    values = request.app.state.settings.get()
    return bool(values.labelmaker_url and values.labelmaker_key)


def _needs_labelmaker(request: Request) -> None:
    if not _ready(request):
        raise LABELMAKER_OFF


def label_view(
    row: LabelRow, draft: DraftRow, tape: Tape, users: dict[int, str], purged: bool = False
) -> Label:
    """What a person sees of a label. `stale` is a design made for another tape."""
    definition: dict[str, Any] = json.loads(row.definition) if row.definition else {}
    params = definition.get("params", {})
    kind = KINDS.get(definition.get("type", ""))
    if kind == "text":
        lines = [str(x) for x in params.get("lines", [])]
    else:
        lines = [
            params.get("asset_id"),
            params.get("name"),
            params.get("location") or params.get("path"),
        ]
        lines = [str(x) for x in lines if x]
    made = definition.get("tape")
    stale = bool(definition) and made != tape.model_dump()
    printed = None
    if row.printed_at is not None:
        printed = Printed(by=users.get(row.printed_by or 0, ""), at=row.printed_at)
    return Label(
        id=row.id,
        draft_id=row.draft_id,
        name=str(json.loads(draft.value).get("name", "")),
        photo_id=draft.photo_id,
        photo_purged=purged,
        crop=crop_of(draft.box, draft.crop),
        state=row.state,  # type: ignore[arg-type]
        stale=stale,
        kind=kind,  # type: ignore[arg-type]
        lines=lines,
        show_qr=bool(params.get("show_qr", False)),
        warnings=[str(w.get("message", "")) for w in json.loads(row.warnings)],
        problem=row.problem,
        picked=row.picked,
        revision=row.revision,
        printed=printed,
    )


def _tape(request: Request) -> Tape:
    return Tape.model_validate(request.app.state.settings.get().label_tape)


async def _prints(db: Any, session_id: str) -> list[Print]:
    rows = await db.fetchall(
        "SELECT p.*, u.name AS by_name FROM prints p JOIN users u ON u.id = p.by_user "
        "WHERE p.session_id = ? ORDER BY p.created_at, p.id",
        (session_id,),
    )
    return [as_print(r, r["by_name"]) for r in rows]


async def _names(db: Any) -> dict[int, str]:
    return {r["id"]: r["name"] for r in await db.fetchall("SELECT id, name FROM users")}


async def _views(request: Request, rows: list[LabelRow]) -> list[Label]:
    db = request.app.state.db
    tape = _tape(request)
    users = await _names(db) if any(r.printed_at for r in rows) else {}
    out = []
    for row in rows:
        draft = await find_draft(db, row.draft_id)
        if draft is not None:  # its photo was deleted: it leaves with the photo
            gone = draft.photo_id is not None and await db.fetchone(
                "SELECT 1 FROM photos WHERE id = ? AND purged_at IS NOT NULL", (draft.photo_id,)
            )
            out.append(label_view(row, draft, tape, users, purged=bool(gone)))
    return out


async def _view_one(request: Request, row: LabelRow) -> Label:
    (view,) = await _views(request, [row]) or [None]
    if view is None:
        raise NOT_FOUND
    return view


async def _all(request: Request, session: SessionRow, rows: list[LabelRow] | None = None):
    db = request.app.state.db
    rows = await session_labels(db, session.id) if rows is None else rows
    return LabelsOut(
        labels=await _views(request, rows),
        tape=_tape(request),
        prints=await _prints(db, session.id),
        ready=_ready(request),
    )


async def require_label(request: Request, label_id: UUID, user: CurrentUser) -> LabelRow:
    """A label, through its session: someone else's looks like it does not exist."""
    row = await find_label(request.app.state.db, str(label_id))
    if row is None:
        raise NOT_FOUND
    await require_session(request, UUID(row.session_id), user)
    if await find_draft(request.app.state.db, row.draft_id) is None:
        raise NOT_FOUND  # its photo is deleted: the label is hidden, and nothing may change it
    return row


@router.get("/sessions/{sid}/labels")
async def get_labels(sid: UUID, request: Request, user: CurrentUser) -> LabelsOut:
    session = await require_session(request, sid, user)
    return await _all(request, session)


@router.post("/sessions/{sid}/labels", status_code=202)
async def make_labels(sid: UUID, request: Request, user: CurrentUser) -> LabelsOut:
    """Queue a design for each saved item without one; stale ones are fitted to the tape now."""
    session = await require_session(request, sid, user)
    _needs_labelmaker(request)
    state = request.app.state
    await fill_asset_ids(state, user, session.id)
    await want_labels(state.db, state.jobs, session.id, user, state=state)
    return await _all(request, session)


@router.post("/labels/{lid}/adjust", status_code=202)
async def adjust_label(lid: UUID, body: AdjustIn, request: Request, user: CurrentUser) -> Label:
    label = await require_label(request, lid, user)
    _needs_labelmaker(request)
    state = request.app.state
    row = await design.adjust(state.db, state.jobs, label, body.revision, body.words, user)
    return await _view_one(request, row)


@router.post("/labels/{lid}/retry", status_code=202)
async def retry_label(lid: UUID, body: RevisionIn, request: Request, user: CurrentUser) -> Label:
    label = await require_label(request, lid, user)
    _needs_labelmaker(request)
    state = request.app.state
    row = await design.retry(state.db, state.jobs, label, body.revision, user)
    return await _view_one(request, row)


@router.get("/labels/{lid}/preview")
async def label_preview(lid: UUID, request: Request, user: CurrentUser) -> Response:
    label = await require_label(request, lid, user)
    row = await request.app.state.db.fetchone(
        "SELECT preview FROM labels WHERE id = ?", (label.id,)
    )
    if row is None or row["preview"] is None:
        raise NOT_FOUND
    return Response(row["preview"], media_type="image/png", headers={"Cache-Control": "no-cache"})


@router.put("/labels/{lid}/pick")
async def pick_label(lid: UUID, body: PickIn, request: Request, user: CurrentUser) -> Label:
    label = await require_label(request, lid, user)
    if body.on and label.state == "waiting":
        _needs_labelmaker(request)
    state = request.app.state
    if body.on and label.state == "waiting":
        await fill_asset_ids(state, user, label.session_id, [label.draft_id])
    row = await design.pick(state.db, state.jobs, label, body.revision, body.on, user)
    return await _view_one(request, row)


@router.get("/labelmaker/tapes")
async def labelmaker_tapes(request: Request, _: AdminUser) -> list[Tape]:
    return await tapes_of(request.app.state.settings.get())


async def tapes_of(values: Any) -> list[Tape]:
    """The tapes the label maker offers. 422 when it is not set up, 502 when it will not answer."""
    if not values.labelmaker_url or not values.labelmaker_key:
        raise ApiError(422, "labelmaker_off", "Connect the label maker first.")
    try:
        return await LabelMaker(values.labelmaker_url, values.labelmaker_key).tapes()
    except LabelMakerError as exc:
        raise ApiError(502, "labelmaker_unreachable", str(exc)) from None


@router.post("/sessions/{sid}/prints", status_code=202)
async def press_print(sid: UUID, body: PrintIn, request: Request, user: CurrentUser) -> Print:
    """Print the chosen labels in the order shot; the same `request_id` is the same print."""
    session = await require_session(request, sid, user)
    _needs_labelmaker(request)
    return await print_labels(request.app.state, session.id, body.request_id, user)


@router.get("/prints/{prid}")
async def get_print(prid: UUID, request: Request, user: CurrentUser) -> Print:
    row = await request.app.state.db.fetchone(
        "SELECT session_id FROM prints WHERE id = ?", (str(prid),)
    )
    if row is None:
        raise NOT_FOUND
    await require_session(request, UUID(row["session_id"]), user)
    return await refresh(request.app.state, str(prid))
