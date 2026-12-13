"""The admin's editable prompts: list, edit, history, reset. Thin routes over `PromptStore`."""

from typing import get_args

from fastapi import APIRouter, Request

from whatsit.auth import AdminUser
from whatsit.errors import ApiError
from whatsit.prompts import PromptStore
from whatsit.schemas import PromptIn, PromptName, PromptVersionOut, PromptView, VersionIn

router = APIRouter(prefix="/api/v1/settings/prompts")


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
