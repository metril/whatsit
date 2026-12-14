import logging
from uuid import UUID

from fastapi import APIRouter, Request, Response

from whatsit.auth import CurrentUser
from whatsit.drafts import add_by_hand, drafts_view
from whatsit.errors import ApiError
from whatsit.recognise import SENDS
from whatsit.schemas import AiStatus, Draft, DraftsOut, HandDraftIn, PauseOut
from whatsit.sessions import require_group, require_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")

AI_OFF = ApiError(409, "ai_off", "AI isn't set up, so photos aren't read.")


@router.get("/ai/status")
async def ai_status(request: Request, _: CurrentUser) -> AiStatus:
    """The same for everyone: no amounts, only whether and why reading is held."""
    pause = request.app.state.jobs.gate()
    on = pause is None or pause.reason != "ai_off"
    values = request.app.state.settings.get()
    return AiStatus(
        on=on,
        provider=values.ai_provider if on else None,
        sends=list(SENDS),
        paused=None if pause is None else PauseOut(reason=pause.reason, message=pause.message),
    )


@router.get("/sessions/{sid}/drafts")
async def get_drafts(sid: UUID, request: Request, user: CurrentUser) -> DraftsOut:
    row = await require_session(request, sid, user)
    return await drafts_view(
        request.app.state.db,
        request.app.state.jobs,
        row,
        homebox_url=request.app.state.settings.get().homebox_url,
    )


def _needs_ai(request: Request) -> None:
    pause = request.app.state.jobs.gate()
    if pause is not None and pause.reason == "ai_off":
        raise AI_OFF


@router.post("/groups/{gid}/recognise", status_code=202)
async def recognise_group(gid: UUID, request: Request, user: CurrentUser) -> Response:
    group = await require_group(request, gid, user)
    _needs_ai(request)
    jobs = request.app.state.jobs
    if not await jobs.readable(group.id):
        raise ApiError(409, "nothing_to_read", "This group has no photos to read yet.")
    await jobs.ask(group.id, user.id)
    return Response(status_code=202)


@router.post("/sessions/{sid}/recognise", status_code=202)
async def recognise_session(sid: UUID, request: Request, user: CurrentUser) -> Response:
    row = await require_session(request, sid, user)
    _needs_ai(request)
    jobs = request.app.state.jobs
    view = await drafts_view(request.app.state.db, jobs, row)
    for group_id, ai in view.groups.items():
        if ai.state in ("unread", "failed", "held") and await jobs.readable(group_id):
            await jobs.ask(group_id, user.id)
    return Response(status_code=202)


@router.post("/groups/{gid}/drafts", status_code=201)
async def hand_draft(gid: UUID, body: HandDraftIn, request: Request, user: CurrentUser) -> Draft:
    group = await require_group(request, gid, user)
    made = await add_by_hand(request.app.state.db, group, body.name, body.quantity)
    if checker := getattr(request.app.state, "checker", None):
        checker.wake()
    try:
        await request.app.state.jobs.touch(group.id)  # nothing is left waiting to read it
    except Exception as exc:
        log.warning("could not tell the reader: %s", type(exc).__name__)
    return made
