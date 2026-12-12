import pytest

from whatsit.main import create_app


def _first(app):
    # Routes added after create_app sit behind the catch-alls; move the newest to the front.
    app.router.routes.insert(0, app.router.routes.pop())


async def test_health(make_client):
    _, c = await make_client()
    r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": "dev"}


async def test_starts_without_spa_and_exposes_state(make_client):
    app, c = await make_client(static_dir=None)
    assert app.state.db and app.state.box and app.state.settings
    assert (await c.get("/")).status_code == 404
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert (await c.get(p)).status_code == 404


@pytest.mark.parametrize("with_spa", [False, True])
async def test_unknown_api_path_is_json_404(make_client, static_dir, with_spa):
    _, c = await make_client(static_dir if with_spa else None)
    for method in ("GET", "POST"):
        r = await c.request(method, "/api/v1/nope")
        assert r.status_code == 404
        assert r.json() == {"error": {"code": "not_found", "message": "Not found"}}


async def test_validation_error_uses_error_shape(make_client):
    _, c = await make_client()
    app, c = await make_client()

    @app.get("/api/v1/_needs_int")
    async def needs_int(n: int):
        return n

    _first(app)

    r = await c.get("/api/v1/_needs_int", params={"n": "abc"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


async def test_unhandled_exception_does_not_leak(make_client):
    app, c = await make_client()

    @app.get("/api/v1/_boom")
    async def boom():
        raise RuntimeError("secret detail /etc/passwd")

    _first(app)

    r = await c.get("/api/v1/_boom")
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal_error", "message": "Internal server error"}}


async def test_spa_deep_link_serves_index(make_client, static_dir):
    _, c = await make_client(static_dir)
    r = await c.get("/settings/connections")
    assert r.status_code == 200 and "spa" in r.text
    assert (await c.get("/")).text == "<html>spa</html>"
    assert (await c.get("/assets/app.js")).text == "console.log(1)"
    assert (await c.head("/")).status_code == 200


@pytest.mark.parametrize(
    "path", ["/../secret.txt", "/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt", "/%00"]
)
async def test_static_path_traversal_blocked(make_client, static_dir, path):
    _, c = await make_client(static_dir)
    r = await c.get(path)
    assert "outside" not in r.text
    assert r.status_code in (200, 404) and (r.status_code == 404 or "spa" in r.text)


def test_create_app_is_a_factory(tmp_path):
    assert create_app(data_dir=tmp_path, static_dir=None) is not create_app(
        data_dir=tmp_path, static_dir=None
    )
