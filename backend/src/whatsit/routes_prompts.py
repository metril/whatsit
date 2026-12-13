"""The admin's editable prompts: list, edit, history, reset. Thin routes over `PromptStore`."""

import asyncio
from email.parser import BytesParser
from email.policy import HTTP
from typing import get_args
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request

from whatsit.ai.types import AiError
from whatsit.auth import AdminUser
from whatsit.errors import ApiError
from whatsit.find.photo import NotAPhoto
from whatsit.prompts import PromptStore
from whatsit.routes_find import MAX_FIND_BYTES
from whatsit.schemas import (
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
MAX_FIELDS = 12
MAX_TEXT = 20_000  # a form field that is not the photo
BAD_FORM = "Send the draft and the example as a form."


def _store(request: Request, name: str) -> PromptStore:
    if name not in get_args(PromptName):
        raise ApiError(404, "prompt_not_found", "There is no such prompt.")
    return request.app.state.ai.prompts


@router.get("")
async def list_prompts(user: AdminUser, request: Request) -> list[PromptView]:
    store = request.app.state.ai.prompts
    return [store.view(name) for name in get_args(PromptName)]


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


async def _form(request: Request) -> dict[str, bytes]:
    """The multipart fields by name. The photo may be up to 20 MB; the rest are short."""
    kind = request.headers.get("content-type", "")
    plain = kind.startswith("application/x-www-form-urlencoded")
    if not plain and not kind.startswith("multipart/form-data"):
        raise ApiError(422, "try_input", BAD_FORM)
    declared = request.headers.get("content-length")
    if (
        declared
        and declared.isascii()
        and declared.isdigit()
        and int(declared) > MAX_FIND_BYTES + 65536
    ):
        raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FIND_BYTES + 65536:
            raise ApiError(413, "picture_too_large", "That photo is over 20 MB.")
    if plain:
        pairs = parse_qsl(bytes(body).decode(errors="replace"), keep_blank_values=True)
        return {k: v.encode() for k, v in pairs[:MAX_FIELDS]}
    try:
        message = BytesParser(policy=HTTP).parsebytes(
            f"Content-Type: {kind}\r\n\r\n".encode() + bytes(body)
        )
        parts = list(message.iter_parts()) if message.is_multipart() else []
        fields = {
            str(p.get_param("name", header="content-disposition")): p.get_payload(decode=True)
            for p in parts
        }
    except (ValueError, TypeError, LookupError):
        raise ApiError(422, "try_input", BAD_FORM) from None
    if len(fields) > MAX_FIELDS or any(
        len(v or b"") > MAX_TEXT for k, v in fields.items() if k != "photo"
    ):
        raise ApiError(422, "try_input", BAD_FORM)
    return {k: v or b"" for k, v in fields.items()}


def _said(fields: dict[str, bytes], key: str) -> str | None:
    try:
        text = fields[key].decode().strip() if key in fields else ""
    except UnicodeDecodeError:
        raise ApiError(422, "try_input", BAD_FORM) from None
    return text or None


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
        fields = await _form(request)
        inp = TryInput(
            photo=fields.get("photo") or None,
            words=_said(fields, "words"),
            collection_id=_said(fields, "collection_id"),
            document_id=_said(fields, "document_id"),
            item_id=_said(fields, "item_id"),
            question=_said(fields, "question"),
        )
        try:
            async with asyncio.timeout(TRY_SECONDS):
                out = await try_prompt(state, user, name, _said(fields, "text") or "", inp)
            state.jobs.answered()
            return out
        except TimeoutError:
            raise ApiError(504, "try_slow", "That took too long. Try again.") from None
        except Paused as stop:
            state.jobs.paused_outside(stop.reason)
            raise ApiError(409, "ai_paused", state.jobs.message(stop.reason)) from None
        except NotAPhoto:
            raise ApiError(
                422, "not_a_photo", "That file isn't a photo whatsit can open."
            ) from None
        except AiError:  # a failure before either side ran
            raise ApiError(502, "ai_failed", "AI couldn't be reached. Try again.") from None
    finally:
        state.trying.discard(user.id)
