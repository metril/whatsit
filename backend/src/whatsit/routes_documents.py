"""Documents from Paperless. Everything here is private to the signed-in person."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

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


@router.post("/check", status_code=202)
async def check_now(request: Request, user: CurrentUser) -> JSONResponse:
    await request.app.state.documents.check_now(user)
    return JSONResponse({"checking": True}, status_code=202)
