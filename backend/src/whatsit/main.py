from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse

from whatsit.db import Database
from whatsit.errors import ApiError, install_error_handlers
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore

VERSION_FILE = Path("/app/VERSION")
DEFAULT_STATIC_DIR = Path("/app/static")


def version() -> str:
    try:
        return VERSION_FILE.read_text().strip() or "dev"
    except OSError:
        return "dev"


async def _encrypted_samples(db: Database) -> list[str]:
    """One stored ciphertext from settings and one from users' tokens, if any exist."""
    samples = []
    row = await db.fetchone("SELECT value FROM settings WHERE encrypted = 1 LIMIT 1")
    if row:
        samples.append(row["value"])
    row = await db.fetchone(
        "SELECT COALESCE(homebox_token, paperless_token) AS t FROM users "
        "WHERE homebox_token IS NOT NULL OR paperless_token IS NOT NULL LIMIT 1"
    )
    if row:
        samples.append(row["t"])
    return samples


def _include_routers(app: FastAPI, extra: Sequence[APIRouter]) -> None:
    """The one place feature routers are added; it must run before the catch-alls below."""
    for router in extra:
        app.include_router(router)


def create_app(
    data_dir: Path = Path("/data"),
    static_dir: Path | None = DEFAULT_STATIC_DIR,
    extra_routers: Sequence[APIRouter] = (),
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        data_dir.mkdir(parents=True, exist_ok=True)
        db = await Database.open(data_dir / "whatsit.db")
        try:
            samples = await _encrypted_samples(db)
            box = SecretBox.open(data_dir, has_secrets=bool(samples))
            for token in samples:
                box.verify(token)
            app.state.db = db
            app.state.box = box
            app.state.settings = await SettingsStore.load(db, box)
            yield
        finally:
            await db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(app)

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": version()}

    _include_routers(app, extra_routers)

    # Auth is enforced per route, so an unknown /api path must not fall through to the SPA.
    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    @app.api_route(
        "/api",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    async def api_not_found(path: str = "") -> None:
        raise ApiError(404, "not_found", "Not found")

    if static_dir is not None and (static_dir / "index.html").is_file():
        _mount_spa(app, static_dir)
    return app


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    root = static_dir.resolve()

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        try:
            candidate = (static_dir / full_path).resolve()
            is_file = candidate.is_file() and root in candidate.parents
        except (ValueError, OSError):  # e.g. NUL byte in the path
            is_file = False
        # Deep links fall back to index.html so client-side routing works.
        return FileResponse(candidate if is_file else static_dir / "index.html")


def app() -> FastAPI:
    """Factory for `uvicorn --factory whatsit.main:app`."""
    return create_app()
