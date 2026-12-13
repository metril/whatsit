"""The admin's editable prompts: list, edit, history, reset. Thin routes over `PromptStore`."""

import asyncio
from typing import get_args

from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import Base64Bytes, BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import ClientDisconnect

from whatsit.ai.types import AiError
from whatsit.auth import AdminUser
from whatsit.drafts import find_items
from whatsit.errors import ApiError
from whatsit.find.photo import NotAPhoto
from whatsit.homebox_client import HomeboxError
from whatsit.prompts import MAX_PROMPT, PromptStore
from whatsit.routes_find import MAX_FIND_BYTES
from whatsit.routes_sessions import IDLE_S
from whatsit.schemas import (
    ItemHit,
    PromptIn,
    PromptName,
    PromptVersionOut,
    PromptView,
    TryOut,
    VersionIn,
)
from whatsit.spending import Paused
from whatsit.try_prompt import TryInput, try_prompt

router = APIRouter(prefix="/api/v1/settings/prompts")

TRY_SECONDS = 90
MAX_PHOTO = MAX_FIND_BYTES  # of the photo, once decoded
MAX_TRY_BYTES = MAX_PHOTO * 4 // 3 + 65536  # the same photo as base64, and the words


def _store(request: Request, name: str) -> PromptStore:
    if name not in get_args(PromptName):
        raise ApiError(404, "prompt_not_found", "There is no such prompt.")
    return request.app.state.ai.prompts


@router.get("")
async def list_prompts(user: AdminUser, request: Request) -> list[PromptView]:
    store = request.app.state.ai.prompts
    return [store.view(name) for name in get_args(PromptName)]


@router.get("/items")
async def prompt_items(
    request: Request,
    user: AdminUser,
    collection_id: str = Query(max_length=100),
    q: str = Query(min_length=1, max_length=100),
) -> list[ItemHit]:
    """For choosing an item to try on: a read-only search of a collection the admin is in."""
    memberships = request.app.state.memberships
    await memberships.require(user, collection_id)  # first: someone else's looks like none
    client = await memberships.client(user, collection_id)
    try:
        return await find_items(client, q, homebox_url=request.app.state.settings.get().homebox_url)
    except HomeboxError as exc:
        raise await memberships.translate(user, collection_id, exc) from None


@router.put("/{name}")
async def put_prompt(name: str, body: PromptIn, user: AdminUser, request: Request) -> PromptView:
    return await _store(request, name).save(name, body.text, body.version, user.id)


@router.post("/{name}/reset")
async def reset_prompt(name: str, body: VersionIn, user: AdminUser, request: Request) -> PromptView:
    return await _store(request, name).reset(name, body.version, user.id)


@router.post("/{name}/restore/{vid}")
async def restore_prompt(
    name: str, vid: int, body: VersionIn, user: AdminUser, request: Request
) -> PromptView:
    return await _store(request, name).restore(name, vid, body.version, user.id)


@router.post("/{name}/keep")
async def keep_prompt(name: str, body: VersionIn, user: AdminUser, request: Request) -> PromptView:
    return await _store(request, name).keep(name, body.version, user.id)


@router.get("/{name}/history")
async def prompt_history(name: str, user: AdminUser, request: Request) -> list[PromptVersionOut]:
    return _store(request, name).history(name)


class TryIn(BaseModel):
    """What a try is sent as: JSON only, so another site can't post it without a preflight."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    text: str = Field(max_length=MAX_PROMPT * 4)  # checked like a save once it is read
    photo: Base64Bytes | None = None
    words: str | None = Field(default=None, max_length=1000)
    collection_id: str | None = Field(default=None, max_length=100)
    document_id: str | None = Field(default=None, max_length=100)
    item_id: str | None = Field(default=None, max_length=100)
    question: str | None = Field(default=None, max_length=1000)


async def _json(request: Request) -> TryIn:
    """The capped body, read with an idle limit, then parsed in one go."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ApiError(415, "unsupported_type", "Send the try as JSON.")
    declared = request.headers.get("content-length")
    if declared and declared.isascii() and declared.isdigit() and int(declared) > MAX_TRY_BYTES:
        raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    data = bytearray()
    chunks = request.stream().__aiter__()
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), IDLE_S)
            except StopAsyncIteration:
                break
            data += chunk
            if len(data) > MAX_TRY_BYTES:
                raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    except (ClientDisconnect, TimeoutError):
        raise ApiError(400, "upload_incomplete", "The photo did not arrive in full.") from None
    try:
        return TryIn.model_validate_json(bytes(data))
    except ValidationError as e:
        raise RequestValidationError(e.errors()) from None


@router.post("/{name}/try")
async def try_route(name: str, user: AdminUser, request: Request) -> TryOut:
    """Runs the draft and the current words on one example, and saves nothing. It spends."""
    _store(request, name)
    state = request.app.state
    pause = state.jobs.find_gate()  # only a pause that will last stops it
    if pause is not None:
        raise ApiError(409, "ai_paused", pause.message)
    if user.id in state.trying:
        raise ApiError(409, "trying", "Already trying a prompt.")
    state.trying.add(user.id)
    try:
        fp = state.jobs.fingerprint()
        try:
            async with asyncio.timeout(TRY_SECONDS):  # a slow trickle can't hold the slot
                body = await _json(request)
        except TimeoutError:
            raise ApiError(400, "upload_incomplete", "The photo did not arrive in full.") from None
        if body.photo is not None and len(body.photo) > MAX_PHOTO:
            raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
        inp = TryInput(
            photo=body.photo or None,
            words=(body.words or "").strip() or None,
            collection_id=(body.collection_id or "").strip() or None,
            document_id=(body.document_id or "").strip() or None,
            item_id=(body.item_id or "").strip() or None,
            question=(body.question or "").strip() or None,
        )
        try:
            async with asyncio.timeout(TRY_SECONDS):
                out = await try_prompt(state, user, name, body.text, inp)
            if out.current.error is None or out.draft.error is None:
                state.jobs.answered(fp)  # a call got through; two failures prove nothing
            return out
        except TimeoutError:
            raise ApiError(504, "try_slow", "That took too long. Try again.") from None
        except Paused as stop:
            state.jobs.paused_outside(stop.reason, fp)
            raise ApiError(409, "ai_paused", state.jobs.message(stop.reason)) from None
        except NotAPhoto:
            raise ApiError(
                422, "not_a_photo", "That file isn't a photo whatsit can open."
            ) from None
        except AiError:  # a failure before either side ran
            raise ApiError(502, "ai_failed", "AI couldn't be reached. Try again.") from None
    finally:
        state.trying.discard(user.id)
