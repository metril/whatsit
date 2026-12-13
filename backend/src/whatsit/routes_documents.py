"""Documents from Paperless. Everything here is private to the signed-in person."""

from fastapi import APIRouter, Request

from whatsit.auth import CurrentUser
from whatsit.documents.choices import get_choices, set_choices
from whatsit.documents.schema import Choices, ChoicesIn

router = APIRouter(prefix="/api/v1/documents")


@router.get("/choices")
async def read_choices(request: Request, user: CurrentUser) -> Choices:
    return await get_choices(request.app.state, user)


@router.put("/choices")
async def write_choices(body: ChoicesIn, request: Request, user: CurrentUser) -> Choices:
    return await set_choices(request.app.state, user, body)
