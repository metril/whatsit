import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, extra: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.extra = extra
        self.status = status
        self.code = code
        self.message = message


def describe_errors(errors: Sequence[Mapping[str, Any]]) -> str:
    """Field and reason only: the submitted value may be a secret, so it is never echoed."""
    parts = []
    for e in errors:
        loc = [str(p) for p in e["loc"] if p not in ("body", "query", "path")]
        parts.append(f"{'.'.join(loc) or 'request'}: {e['msg']}")
    return "; ".join(parts)


def _body(
    status: int,
    code: str,
    message: str,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, **(extra or {})}},
        status_code=status,
        headers=headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError) -> JSONResponse:
        return _body(exc.status, exc.code, exc.message, extra=exc.extra)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        names = {404: ("not_found", "Not found"), 405: ("method_not_allowed", "Method not allowed")}
        code, message = names.get(exc.status_code, ("http_error", str(exc.detail)))
        return _body(exc.status_code, code, message, exc.headers)  # keeps Allow on a 405

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _body(422, "validation_error", describe_errors(exc.errors()))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", exc_info=exc)
        return _body(500, "internal_error", "Internal server error")
