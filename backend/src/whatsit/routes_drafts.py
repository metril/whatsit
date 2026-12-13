import json
import logging
from uuid import UUID

from fastapi import APIRouter, Query, Request

from whatsit import autosave, drafts, undo
from whatsit.auth import CurrentUser
from whatsit.errors import ApiError
from whatsit.recognise.tags import tags_for
from whatsit.schemas import (
    AutoSaveIn,
    CorrectIn,
    CustomField,
    Draft,
    DraftEdit,
    FieldRules,
    ItemHit,
    MergeIn,
    RevisionIn,
    Session,
    SureOut,
    Tag,
    TargetIn,
    UndoIn,
)
from whatsit.sessions import NOT_FOUND, DraftRow, find_draft, require_draft, require_session
from whatsit.spending import stamp

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


def _link(request: Request) -> str | None:
    return request.app.state.settings.get().homebox_url


def _wake(request: Request) -> None:
    if checker := getattr(request.app.state, "checker", None):
        checker.wake()


async def _picked(
    request: Request, user: CurrentUser, draft: DraftRow, ids: list[str]
) -> list[Tag]:
    """Tags of the collection, or ones the draft already has (Homebox may have lost them since)."""
    listed = await tags_for(request.app.state, user, draft.collection_id, for_ai=False)
    known = {t.id: t for t in listed or []}
    for t in json.loads(draft.value).get("tags", []):
        known.setdefault(t["id"], Tag(**t))
    picked: list[Tag] = []
    for tag_id in dict.fromkeys(ids):
        if tag_id not in known:
            raise ApiError(422, "bad_tag", "Pick tags from this collection.")
        picked.append(known[tag_id])
    return picked


def _custom(
    request: Request, given: dict[str, str] | None
) -> tuple[dict[str, str] | None, list[str]]:
    """Only names the admin configured, spelled as configured, and the names dropped because the
    admin has since removed them. A name since removed is dropped."""
    if given is None:
        return None, []
    rules = FieldRules.model_validate(request.app.state.settings.get().field_rules)
    names = {r.name.casefold(): r.name for r in rules.custom}
    out: dict[str, str] = {}
    dropped: list[str] = []
    for name, value in given.items():
        if (known := names.get(" ".join(name.split()).casefold())) is not None:
            out[known] = value.strip()
        else:
            dropped.append(name)
    if dropped:
        log.info("dropped %d removed custom field(s)", len(dropped))
    return out, dropped


@router.get("/custom-fields")
async def custom_fields(request: Request, _: CurrentUser) -> list[CustomField]:
    """The names of the Homebox fields the AI may fill, for review. No rules, so no admin words."""
    rules = FieldRules.model_validate(request.app.state.settings.get().field_rules)
    return [CustomField(name=r.name) for r in rules.custom]


@router.patch("/drafts/{did}")
async def patch_draft(did: UUID, body: DraftEdit, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    tags = (
        await _picked(request, user, draft, body.tags) if "tags" in body.model_fields_set else None
    )
    custom, dropped = _custom(request, body.custom)
    made = await drafts.edit(
        request.app.state.db,
        draft,
        body,
        user,
        tags=tags,
        homebox_url=_link(request),
        custom=custom,
    )
    if checker := getattr(request.app.state, "checker", None):
        checker.wake()
    return made.model_copy(update={"dropped_custom": dropped})


@router.post("/drafts/{did}/approve")
async def approve_draft(did: UUID, body: RevisionIn, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    return await drafts.approve(
        request.app.state.db,
        request.app.state.memberships,
        draft,
        body.revision,
        user,
        homebox_url=_link(request),
    )


@router.post("/drafts/{did}/correct", status_code=202)
async def correct_draft(did: UUID, body: CorrectIn, request: Request, user: CurrentUser) -> Draft:
    """Say in words what is wrong: the photos are read again with the words, as a queued job."""
    draft = await require_draft(request, did, user)
    return await drafts.ask_correction(
        request.app.state.db,
        request.app.state.jobs,
        draft,
        body.revision,
        body.words,
        user,
        homebox_url=_link(request),
    )


@router.post("/sessions/{sid}/merge")
async def merge_drafts(sid: UUID, body: MergeIn, request: Request, user: CurrentUser) -> Draft:
    """Fold drafts into the first one chosen. All or nothing."""
    session = await require_session(request, sid, user)
    db = request.app.state.db
    found = []
    for pick in (body.keep, *body.others):
        draft = await find_draft(db, pick.id)
        if draft is None or draft.session_id != session.id:
            raise NOT_FOUND
        found.append((draft, pick.revision))
    made = await drafts.merge(
        db, request.app.state.jobs, *found[0], found[1:], homebox_url=_link(request)
    )
    _wake(request)
    return made


@router.post("/drafts/{did}/split", status_code=201)
async def split_draft(did: UUID, body: RevisionIn, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    made = await drafts.split(
        request.app.state.db, draft, body.revision, homebox_url=_link(request)
    )
    _wake(request)
    return made


@router.post("/drafts/{did}/undo")
async def undo_draft(did: UUID, body: UndoIn, request: Request, user: CurrentUser) -> Draft:
    """Take a saved item back out of Homebox when nobody changed it there (or `anyway`)."""
    draft = await require_draft(request, did, user)
    return await undo.undo(
        request.app.state.db,
        request.app.state.memberships,
        draft,
        body.revision,
        body.anyway,
        user,
        homebox_url=_link(request),
    )


@router.post("/sessions/{sid}/approve-sure")
async def approve_sure(sid: UUID, request: Request, user: CurrentUser) -> SureOut:
    row = await require_session(request, sid, user)
    approved, left = await drafts.approve_sure(
        request.app.state.db, request.app.state.memberships, request.app.state.jobs, row, user
    )
    return SureOut(approved=approved, left=left)


@router.post("/drafts/{did}/target")
async def target_draft(did: UUID, body: TargetIn, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    client = None
    if body.item_id is not None:
        client = await request.app.state.memberships.client(user, draft.collection_id)
    return await drafts.set_target(
        request.app.state.db,
        client,
        draft,
        body.revision,
        body.item_id,
        body.add_quantity,
        homebox_url=_link(request),
    )


@router.get("/sessions/{sid}/items")
async def session_items(
    sid: UUID, request: Request, user: CurrentUser, q: str = Query(min_length=1, max_length=100)
) -> list[ItemHit]:
    """For "add photos to an item that is there": a search of the session's collection."""
    row = await require_session(request, sid, user)
    client = await request.app.state.memberships.client(user, row.collection_id)
    return await drafts.find_items(client, q, homebox_url=_link(request))


@router.post("/drafts/{did}/skip")
async def skip_draft(did: UUID, body: RevisionIn, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    return await drafts.skip(request.app.state.db, draft, body.revision, homebox_url=_link(request))


@router.post("/drafts/{did}/reopen")
async def reopen_draft(did: UUID, body: RevisionIn, request: Request, user: CurrentUser) -> Draft:
    draft = await require_draft(request, did, user)
    return await drafts.reopen(
        request.app.state.db, draft, body.revision, homebox_url=_link(request)
    )


@router.get("/sessions/{sid}/tags")
async def session_tags(sid: UUID, request: Request, user: CurrentUser) -> list[Tag]:
    """For the tag picker: the collection's tags, whether or not the AI is told them."""
    row = await require_session(request, sid, user)
    return await tags_for(request.app.state, user, row.collection_id, for_ai=False) or []


@router.post("/sessions/{sid}/save", status_code=202)
async def save_session(sid: UUID, request: Request, user: CurrentUser) -> dict[str, int]:
    """Save every approved draft of the session (and retry the ones that did not save)."""
    row = await require_session(request, sid, user)
    return {"queued": await request.app.state.saver.save_session(row.id)}


@router.put("/sessions/{sid}/auto-save")
async def put_auto_save(
    sid: UUID, body: AutoSaveIn, request: Request, user: CurrentUser
) -> Session:
    """Switch auto-save on or off: while on, sure drafts read from now on go to Homebox as they
    are found, with the key of whoever switched it on."""
    row = await require_session(request, sid, user)
    return await autosave.set_auto_save(
        request.app.state.db,
        request.app.state.memberships,
        row,
        body.on,
        user,
        now=stamp(request.app.state.jobs.now()),
    )
