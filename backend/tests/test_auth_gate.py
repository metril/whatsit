from conftest import login_as
from fastapi import APIRouter
from fastapi.routing import APIRoute

from whatsit.auth import AdminUser, CurrentUser, admin_user, current_user

GATES = {current_user, admin_user}
# Reachable without a session, by exact method and path. Everything else needs a session.
_ALL = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
OPEN = {
    "/api/v1/health": {"GET", "HEAD"},
    "/api/v1/auth/me": {"GET", "HEAD"},
    "/api/v1/auth/setup": {"POST"},
    "/api/v1/auth/login": {"GET", "HEAD"},
    "/api/v1/auth/callback": {"GET", "HEAD"},
    "/api/{path:path}": _ALL,  # the two catch-alls only answer a JSON 404
    "/api": _ALL,
    "/{full_path:path}": {"GET", "HEAD"},  # the SPA's static files
}


def _calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from _calls(dep)


def _walk(routes, prefix="", inherited=frozenset()):
    """Yield (path, gated) for every route, following routers included into the app.

    A route type this walk does not know (websocket, Starlette route, mount) is yielded as
    gated=None so the check fails instead of silently skipping it.
    """
    for route in routes:
        if hasattr(route, "original_router"):  # an included router wraps its routes
            ctx = route.include_context
            more = {d.dependency for d in ctx.dependencies}
            yield from _walk(route.original_router.routes, prefix + ctx.prefix, inherited | more)
        elif isinstance(route, APIRoute):
            gated = bool(GATES & (set(_calls(route.dependant)) | inherited))
            yield prefix + route.path, gated, set(route.methods or ())
        else:
            yield prefix + getattr(route, "path", repr(route)), None, set()


def ungated_routes(app):
    found = []
    for path, gated, methods in _walk(app.router.routes):
        if gated is None or (not gated and not methods <= OPEN.get(path, set())):
            found.append(path)
        elif gated and path in set(OPEN) - {"/api/v1/health"} and path.startswith("/api/v1/auth/"):
            found.append(path)  # an auth route that is meant to be open must stay open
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


async def test_every_api_route_requires_auth(make_client, static_dir):
    app, _ = await make_client(static_dir)
    paths = [p for p, *_ in _walk(app.router.routes)]
    for expected in ("/api/v1/auth/me", "/api/v1/auth/logout", "/api/v1/auth/oidc-test",
                     "/{full_path:path}"):  # fmt: skip
        assert expected in paths  # the walk really sees included routers and the SPA
    assert ungated_routes(app) == []
    gated = {p: g for p, g, _ in _walk(app.router.routes)}
    assert gated["/api/v1/auth/logout"] and gated["/api/v1/auth/oidc-test"]
    assert not gated["/api/v1/auth/me"]


def _kinds():
    from starlette.responses import PlainTextResponse
    from starlette.routing import Mount, Route, WebSocketRoute

    async def ok(request):
        return PlainTextResponse("x")

    async def ws(socket):
        await socket.close()

    r = APIRouter()

    @r.get("/api/v1/_open")
    async def open_():
        return {}

    @r.get("/api/v1/auth/extra")  # a new auth route is not open unless listed
    async def extra():
        return {}

    @r.delete("/api/v1/auth/me")  # open path, but not for this method
    async def delete_me():
        return {}

    @r.get("/outside")
    async def outside():
        return {}

    @r.websocket("/api/v1/_ws")
    async def api_ws(socket):
        await socket.close()

    return {
        "/api/v1/_open": r,
        "/api/v1/auth/extra": r,
        "/outside": r,
        "/api/v1/_ws": r,
        "/api/v1/_route": Route("/api/v1/_route", ok),
        "/api/v1/_socket": WebSocketRoute("/api/v1/_socket", ws),
        "/api/v1/_mount": Mount("/api/v1/_mount", routes=[Route("/x", ok)]),
    }


async def test_route_check_flags_every_kind_of_ungated_route(make_client):
    app, _ = await make_client(routers=(_kinds()["/outside"],))
    found = set(ungated_routes(app))
    assert {"/api/v1/_open", "/api/v1/auth/extra", "/outside", "/api/v1/_ws"} <= found
    assert "/api/v1/auth/me" in found  # only through its DELETE
    for key in ("/api/v1/_route", "/api/v1/_socket", "/api/v1/_mount"):
        app.router.routes.insert(0, _kinds()[key])
    found = set(ungated_routes(app))
    assert {"/api/v1/_route", "/api/v1/_socket", "/api/v1/_mount"} <= found


async def test_gate_on_include_router_dependencies_counts(make_client):
    from fastapi import Depends

    app, _ = await make_client()
    r = APIRouter()

    @r.get("/api/v1/_inherited")
    async def inherited():
        return {}

    app.include_router(r, dependencies=[Depends(current_user)])
    assert "/api/v1/_inherited" not in ungated_routes(app)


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
