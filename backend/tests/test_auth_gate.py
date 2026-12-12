from conftest import login_as
from fastapi import APIRouter
from fastapi.routing import APIRoute

from whatsit.auth import AdminUser, CurrentUser, admin_user, current_user

ALLOWED = ("/api/v1/health", "/api/v1/auth/")
GATES = {current_user, admin_user}


def _calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from _calls(dep)


def _walk(routes, prefix="", inherited=frozenset()):
    """Yield (path, gates) for every API route, following routers included into the app."""
    for route in routes:
        if hasattr(route, "original_router"):  # an included router wraps its routes
            ctx = route.include_context
            more = {d.dependency for d in ctx.dependencies}
            yield from _walk(route.original_router.routes, prefix + ctx.prefix, inherited | more)
        elif isinstance(route, APIRoute):
            gates = GATES & (set(_calls(route.dependant)) | inherited)
            yield prefix + route.path, gates


def ungated_routes(app):
    """Paths of API routes with neither health/auth/* status nor a session dependency."""
    found = []
    for path, gates in _walk(app.router.routes):
        if not path.startswith("/api/") or path.startswith(ALLOWED):
            continue
        if path == "/api/{path:path}":
            continue  # the catch-all only ever answers a JSON 404
        if not gates:
            found.append(path)
    return found


def _router():
    r = APIRouter()

    @r.get("/api/v1/_who")
    async def who(user: CurrentUser):
        return user

    @r.get("/api/v1/_admin")
    async def admin(user: AdminUser):
        return user

    @r.get("/api/v1/_open")
    async def open_():
        return {}

    return r


async def test_every_api_route_requires_auth(make_client):
    app, _ = await make_client()
    paths = [p for p, _ in _walk(app.router.routes)]
    assert "/api/v1/auth/me" in paths  # the walk really sees included routers
    assert ungated_routes(app) == []


async def test_route_check_flags_an_ungated_route(make_client):
    app, _ = await make_client(routers=(_router(),))
    assert ungated_routes(app) == ["/api/v1/_open"]


async def test_current_user_and_admin_user(make_client):
    app, c = await make_client(routers=(_router(),))
    for path in ("/api/v1/_who", "/api/v1/_admin"):
        r = await c.get(path)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "auth_required")
    user = await login_as(c, admin=False)
    assert (await c.get("/api/v1/_who")).json() == user.model_dump()
    r = await c.get("/api/v1/_admin")
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required")
    admin = await login_as(c, admin=True)
    assert admin.is_admin
    assert (await c.get("/api/v1/_admin")).json() == admin.model_dump()


async def test_deleted_user_session_is_signed_out(make_client):
    app, c = await make_client(routers=(_router(),))
    user = await login_as(c, admin=True)
    await app.state.db.execute("DELETE FROM users WHERE id = ?", (user.id,))
    assert (await c.get("/api/v1/_who")).status_code == 401


async def test_tampered_cookie_is_signed_out(make_client):
    app, c = await make_client(routers=(_router(),))
    await login_as(c, admin=True)
    from whatsit import session

    c.cookies.set(session.COOKIE, c.cookies[session.COOKIE] + "x")
    assert (await c.get("/api/v1/_who")).status_code == 401


async def test_auth_me_stays_open(make_client):
    _, c = await make_client()
    assert (await c.get("/api/v1/auth/me")).status_code == 200
