import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from whatsit import (
    auth,
    routes_ai,
    routes_chat,
    routes_collections,
    routes_connections,
    routes_documents,
    routes_drafts,
    routes_find,
    routes_labels,
    routes_prompts,
    routes_scan,
    routes_sessions,
    routes_settings,
    routes_tidy,
)
from whatsit.ai.client import Ai
from whatsit.cleanup import Cleaner
from whatsit.db import Database
from whatsit.documents.check import DocumentChecker
from whatsit.documents.save import save_receipt
from whatsit.dupes import Checker
from whatsit.errors import ApiError, install_error_handlers
from whatsit.jobs import Jobs
from whatsit.labels.printing import PrintMover
from whatsit.memberships import Memberships
from whatsit.photos import PhotoStore
from whatsit.pictures import PictureWorker
from whatsit.prompts import PromptStore
from whatsit.saving import Saver
from whatsit.secretbox import SecretBox
from whatsit.session import SessionMiddleware
from whatsit.settings import SettingsStore
from whatsit.spending import Spending
from whatsit.storage import (
    MISMATCH,
    WrongPhotosFolder,
    check_identity,
    migrate_layout,
    resolve_dirs,
)
from whatsit.tidy.suggest import Tidier

log = logging.getLogger(__name__)

VERSION_FILE = Path("/app/VERSION")
DEFAULT_STATIC_DIR = Path("/app/static")


# No unsafe-inline or unsafe-eval: the built app has no inline script or style. Camera is for the
# photo screen; blob: and data: images are previews of photos not yet uploaded.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(self)",
}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
UNHASHED_CACHE = "no-cache"  # revalidate every time, so an upgrade shows up at once
HASHED_CACHE = "public, max-age=31536000, immutable"  # file names under /assets carry a hash


class SecurityHeaders:
    """Outermost layer, so errors raised anywhere (even a 500) carry the headers too."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_wrapper)


# These GET routes change state (a sign-in is started or used up), so HEAD must not run them.
_NO_HEAD = frozenset({"/api/v1/auth/login", "/api/v1/auth/callback"})


class HeadAsGet:
    """HEAD on /api runs the GET route and drops the body; plain routes would answer 405."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or scope["method"] != "HEAD"
            or not path.startswith("/api/")
            or path in _NO_HEAD
        ):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app({**scope, "method": "GET"}, receive, send_wrapper)


def version() -> str:
    try:
        return VERSION_FILE.read_text().strip() or "dev"
    except OSError:
        return "dev"


async def encrypted_samples(db: Database) -> list[str]:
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
    app.include_router(auth.router)
    app.include_router(routes_settings.router)
    app.include_router(routes_prompts.router)
    app.include_router(routes_connections.router)
    app.include_router(routes_collections.router)
    app.include_router(routes_sessions.router)
    app.include_router(routes_ai.router)
    app.include_router(routes_drafts.router)
    app.include_router(routes_labels.router)
    app.include_router(routes_documents.router)
    app.include_router(routes_scan.router)
    app.include_router(routes_find.router)
    app.include_router(routes_tidy.router)
    app.include_router(routes_chat.router)
    for router in extra:
        app.include_router(router)


def create_app(
    data_dir: Path = Path("/data"),
    photos_dir: Path | str = "auto",
    cache_dir: Path | str = "auto",
    static_dir: Path | None = DEFAULT_STATIC_DIR,
    extra_routers: Sequence[APIRouter] = (),
    print_mover_s: float | None = 5.0,
) -> FastAPI:  # None: no mover (tests that do not want one)
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        data_dir.mkdir(parents=True, exist_ok=True)
        db = await Database.open(data_dir / "whatsit.db")
        try:
            samples = await encrypted_samples(db)
            box = SecretBox.open(data_dir, has_secrets=bool(samples))
            for token in samples:
                box.verify(token)
            app.state.db = db
            app.state.box = box
            app.state.settings = await SettingsStore.load(db, box)
            app.state.memberships = Memberships(db, box, app.state.settings)
            dirs = resolve_dirs(data_dir, photos_dir, cache_dir)
            app.state.photos_dir, app.state.cache_dir = dirs.photos, dirs.cache
            app.state.storage_note = dirs.note
            old = data_dir / "photos"
            live = await db.fetchall("SELECT session_id, id FROM photos WHERE purged_at IS NULL")
            wanted = [(r["session_id"], r["id"]) for r in live]
            await asyncio.to_thread(migrate_layout, old, dirs.photos, dirs.cache)
            try:  # before anything is swept: the wrong folder changes nothing
                ident = await asyncio.to_thread(
                    check_identity, dirs.photos, old, app.state.settings.get().photos_id, wanted
                )
            except WrongPhotosFolder:
                log.error(MISMATCH)
                raise
            if ident != app.state.settings.get().photos_id:
                await app.state.settings.update_internal({"photos_id": ident})
            app.state.photos = PhotoStore(db, dirs.photos, dirs.cache)
            app.state.pictures = PictureWorker(db, app.state.photos)
            app.state.spending = Spending(db, app.state.settings)
            prompts = await PromptStore.load(db)
            app.state.prompts = prompts
            app.state.ai = Ai(app.state.spending, app.state.settings, prompts=prompts)
            app.state.jobs = Jobs(app.state)
            app.state.checker = Checker(app.state)
            app.state.saver = Saver(app.state)
            app.state.save_receipt = save_receipt  # the checker resumes saves through this
            app.state.documents = DocumentChecker(app.state)
            app.state.tidier = Tidier(app.state)
            app.state.cleaner = Cleaner(app.state)
            app.state.print_mover = PrintMover(app.state, every_s=print_mover_s or 5.0)
            app.state.pictures.on_ready.append(app.state.jobs.on_photo_ready)
            await app.state.photos.recover()
            await app.state.spending.recover()
            if not app.state.settings.get().session_secret:
                await app.state.settings.update_internal(
                    {"session_secret": secrets.token_urlsafe(48)}
                )
            app.state.setup = auth.SetupState()
            if not app.state.settings.get().oidc_active:
                log.info("Setup code: %s", app.state.setup.code)
            await app.state.pictures.start()
            await app.state.jobs.start()
            await app.state.checker.start()
            await app.state.saver.start()
            await app.state.documents.start()
            await app.state.tidier.start()
            await app.state.cleaner.start()
            if print_mover_s is not None:
                await app.state.print_mover.start()
            try:
                yield
            finally:
                await app.state.print_mover.stop()
                await app.state.cleaner.stop()
                await app.state.tidier.stop()
                await app.state.documents.stop()
                await app.state.saver.stop()
                await app.state.checker.stop()
                await app.state.jobs.stop()
                await app.state.pictures.stop()
                await app.state.photos.close()
        finally:
            await db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.data_dir = data_dir
    app.state.photos_dir = photos_dir
    app.state.cache_dir = cache_dir
    app.state.storage_note = None
    app.state.oidc_tests = {}
    app.state.activation_lock = asyncio.Lock()
    app.state.finding = set()  # people with a find under way: one at a time
    app.state.trying = set()  # admins with a try of a prompt under way: one at a time
    app.state.chatting = set()  # people with a chat question under way: one at a time
    app.add_middleware(SessionMiddleware)
    install_error_handlers(app)
    build_stack = app.build_middleware_stack
    app.build_middleware_stack = lambda: SecurityHeaders(HeadAsGet(build_stack()))  # type: ignore[method-assign]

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
    async def api_not_found(request: Request, path: str = "") -> None:
        # These catch-alls match every method, so they hide Starlette's own 405 for a known path.
        allowed = set()
        for route in app.routes:
            # Included routers have no path of their own; the SPA's catch-all is not an API route.
            is_api = getattr(route, "path", "/api/").startswith("/api/")
            if is_api and getattr(route, "endpoint", None) is not api_not_found:
                for method in METHODS:
                    match, _ = route.matches({**request.scope, "method": method})
                    if match == Match.FULL:
                        allowed.add(method)
        if allowed:
            if "GET" in allowed and request.url.path not in _NO_HEAD:
                allowed.add("HEAD")  # those two routes refuse HEAD, so Allow must not offer it
            raise StarletteHTTPException(405, headers={"Allow": ", ".join(sorted(allowed))})
        raise ApiError(404, "not_found", "Not found")

    if static_dir is not None and (static_dir / "index.html").is_file():
        _mount_spa(app, static_dir)
    return app


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    root = static_dir.resolve()
    assets = (static_dir / "assets").resolve()

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        try:
            candidate = (static_dir / full_path).resolve()
            is_file = candidate.is_file() and root in candidate.parents
        except (ValueError, OSError):  # e.g. NUL byte in the path
            is_file = False
        if is_file and assets in candidate.parents:
            return FileResponse(candidate, headers={"Cache-Control": HASHED_CACHE})
        # A missing asset must not turn into the app: the browser would run HTML as a script.
        if full_path == "assets" or full_path.startswith("assets/"):
            raise ApiError(404, "not_found", "Not found")
        # Deep links fall back to index.html so client-side routing works.
        return FileResponse(
            candidate if is_file else static_dir / "index.html",
            headers={"Cache-Control": UNHASHED_CACHE},
        )
