import pytest
from conftest import layout
from cryptography.fernet import Fernet
from fastapi import APIRouter, Request

from whatsit.db import Database
from whatsit.main import create_app
from whatsit.secretbox import SecretBox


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


def _routes():
    r = APIRouter()

    @r.get("/api/v1/_needs_int")
    async def needs_int(n: int):
        return n

    @r.get("/api/v1/_boom")
    async def boom():
        raise RuntimeError("secret detail /etc/passwd")

    @r.post("/api/v1/_set")
    async def set_(request: Request):
        await request.app.state.settings.update(await request.json())

    return r


async def test_validation_error_uses_error_shape(make_client):
    _, c = await make_client(routers=[_routes()])
    r = await c.get("/api/v1/_needs_int", params={"n": "abc"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert "n:" in err["message"] and "integer" in err["message"] and "abc" not in err["message"]


async def test_unhandled_exception_does_not_leak(make_client):
    _, c = await make_client(routers=[_routes()])
    r = await c.get("/api/v1/_boom")
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal_error", "message": "Internal server error"}}


async def test_settings_validation_leaks_neither_to_client_nor_log(make_client, caplog):
    caplog.set_level("DEBUG")
    _, c = await make_client(routers=[_routes()])
    r = await c.post("/api/v1/_set", json={"homebox_url": "ftp://leakme.example.com"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"
    assert "homebox_url" in r.json()["error"]["message"]
    assert "leakme" not in r.text and "leakme" not in caplog.text


async def test_unknown_api_head_and_bare_api_are_json_404(make_client, static_dir):
    _, c = await make_client(static_dir)
    for method, path in [
        ("HEAD", "/api/v1/nope"),
        ("GET", "/api"),
        ("GET", "/api/"),
        ("HEAD", "/api"),
    ]:
        r = await c.request(method, path)
        assert r.status_code == 404, (method, path)
        assert "spa" not in r.text
    assert (await c.get("/api")).json()["error"]["code"] == "not_found"


async def test_extra_routers_win_over_catch_alls(make_client, static_dir):
    _, c = await make_client(static_dir, routers=[_routes()])
    assert (await c.get("/api/v1/_needs_int", params={"n": 3})).json() == 3


async def _seed(data_dir, *, setting=False, user_token=False, key=True):
    db = await Database.open(data_dir / "whatsit.db")
    box = SecretBox.open(data_dir, has_secrets=False)
    if setting:
        await db.execute(
            "INSERT INTO settings (key, value, encrypted) VALUES ('anthropic_key', ?, 1)",
            (box.encrypt("k"),),
        )
    if user_token:
        await db.execute(
            "INSERT INTO users (issuer, subject, name, homebox_token, created_at) "
            "VALUES ('i', 's', 'n', ?, 't')",
            (box.encrypt("tok"),),
        )
    await db.close()
    return box


@pytest.mark.parametrize("where", ["setting", "user_token"])
async def test_missing_key_detected_from_settings_and_from_user_tokens(data_dir, where):
    await _seed(data_dir, **{where: True})
    (data_dir / "secret.key").unlink()
    app = create_app(**layout(data_dir), static_dir=None)
    with pytest.raises(RuntimeError, match="secret.key"):
        async with app.router.lifespan_context(app):
            pass
    assert not (data_dir / "secret.key").exists()


@pytest.mark.parametrize("where", ["setting", "user_token"])
async def test_wrong_key_stops_startup(data_dir, where):
    await _seed(data_dir, **{where: True})
    (data_dir / "secret.key").write_bytes(Fernet.generate_key())
    app = create_app(**layout(data_dir), static_dir=None)
    with pytest.raises(RuntimeError, match="secret.key"):
        async with app.router.lifespan_context(app):
            pass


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
    assert create_app(**layout(tmp_path / "d"), static_dir=None) is not create_app(
        **layout(tmp_path / "d"), static_dir=None
    )


async def test_url_parse_error_not_in_response(make_client):
    _, c = await make_client(routers=[_routes()])
    r = await c.post("/api/v1/_set", json={"homebox_url": "https://us:PW@exa\u2100mple.com"})
    assert r.status_code == 422 and "PW" not in r.text


async def test_head_works_on_get_routes(make_client):
    _, c = await make_client()
    for path in ("/api/v1/health", "/api/v1/auth/me"):
        r = await c.head(path)
        assert r.status_code == 200 and r.content == b"", path


@pytest.mark.parametrize("with_spa", [False, True])
async def test_wrong_method_on_known_route_is_405_with_allow(make_client, static_dir, with_spa):
    _, c = await make_client(static_dir if with_spa else None)
    r = await c.post("/api/v1/health")
    assert r.status_code == 405
    assert r.json() == {"error": {"code": "method_not_allowed", "message": "Method not allowed"}}
    assert set(r.headers["allow"].replace(" ", "").split(",")) == {"GET", "HEAD"}
    r = await c.get("/api/v1/auth/logout")
    assert r.status_code == 405 and r.headers["allow"] == "POST"


async def test_unhashed_files_are_never_cached_and_assets_for_a_year(make_client, static_dir):
    (static_dir / "favicon.svg").write_text("<svg/>")
    _, c = await make_client(static_dir)
    for path in ("/", "/items/42", "/index.html", "/favicon.svg"):
        r = await c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
    r = await c.get("/assets/app.js")
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    r = await c.head("/assets/app.js")
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


async def test_missing_asset_is_404_not_the_app(make_client, static_dir):
    _, c = await make_client(static_dir)
    for path in ("/assets/gone.js", "/assets/sub/gone.css", "/assets"):
        r = await c.get(path)
        assert r.status_code == 404 and "spa" not in r.text, path
        assert r.json()["error"]["code"] == "not_found"


SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(self)",
}


async def test_security_headers_on_every_response(make_client, static_dir):
    (static_dir / "favicon.svg").write_text("<svg/>")
    _, c = await make_client(static_dir, routers=[_routes()])
    requests = [
        ("GET", "/"),
        ("GET", "/items/42"),
        ("GET", "/favicon.svg"),
        ("GET", "/assets/app.js"),
        ("GET", "/assets/gone.js"),
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/nope"),
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/settings"),  # 401
        ("POST", "/api/v1/health"),  # 405
        ("GET", "/api/v1/_needs_int?n=x"),  # 422
        ("GET", "/api/v1/_boom"),  # 500
        ("GET", "/api/v1/auth/login"),  # redirect
    ]
    for method, path in requests:
        r = await c.request(method, path)
        for name, value in SECURITY_HEADERS.items():
            assert r.headers.get(name) == value, (method, path, r.status_code, name)
        assert "unsafe" not in r.headers["content-security-policy"]
