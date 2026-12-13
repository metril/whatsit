"""Find: one photo in, the items it looks like out. Read-only and forgotten.

Nothing is stored and nothing is written to Homebox. The photo is read from the request into
memory, looked at and dropped; only the spending rows are kept.
"""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Request

from whatsit.ai.types import AiError
from whatsit.auth import CurrentUser
from whatsit.errors import ApiError
from whatsit.find.photo import NotAPhoto
from whatsit.find.run import find
from whatsit.homebox_client import HomeboxError
from whatsit.schemas import Found
from whatsit.spending import Paused

router = APIRouter(prefix="/api/v1/collections")

MAX_FIND_BYTES = 20 * 1024 * 1024
FIND_SECONDS = 90

LIMIT = "This month's AI limit is reached, so Find is paused until it's raised or the month ends."
NOT_READ = "AI couldn't look at this photo. Try again."
AI_OFF = "AI isn't set up, so Find can't look at photos."


def paused(reason: str, message: str) -> ApiError:
    if reason == "ai_off":
        message = AI_OFF
    elif reason == "limit":
        message = LIMIT
    return ApiError(409, "ai_paused", message)


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isascii() and declared.isdigit() and int(declared) > MAX_FIND_BYTES:
        raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_FIND_BYTES:
            raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    return bytes(data)


@router.post("/{cid}/find")
async def find_route(cid: Annotated[UUID, Path()], request: Request, user: CurrentUser) -> Found:
    state = request.app.state
    collection_id = str(cid)
    await state.memberships.require(user, collection_id)  # first: a stranger learns nothing
    pause = state.jobs.find_gate()
    if pause is not None:
        raise paused(pause.reason, pause.message)
    if user.id in state.finding:
        raise ApiError(409, "finding", "Already finding something.")
    state.finding.add(user.id)
    try:
        data = await _body(request)
        client = await state.memberships.client(user, collection_id)
        fp = state.jobs.fingerprint()  # what this call was made under
        try:
            async with asyncio.timeout(FIND_SECONDS):
                found = await find(state, user, client, data)
            state.jobs.answered(fp)
            return found
        except TimeoutError:
            raise ApiError(504, "find_slow", "That took too long. Try again.") from None
        except Paused as stop:
            state.jobs.paused_outside(stop.reason, fp)
            raise paused(stop.reason, state.jobs.message(stop.reason)) from None
        except NotAPhoto:
            raise ApiError(
                422, "not_a_photo", "That file isn't a photo whatsit can open."
            ) from None
        except AiError as exc:
            reached = "AI couldn't be reached. Try again in a moment."
            text = reached if exc.kind in ("connection", "rate_limit") else NOT_READ
            raise ApiError(502, "ai_failed", text) from None
        except HomeboxError as exc:
            raise await state.memberships.translate(user, collection_id, exc) from None
    finally:
        state.finding.discard(user.id)
