import logging
import re

from conftest import layout, new_client, session_cookie

from whatsit import session

CODE_RE = re.compile(r"^[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")


async def _setup(client, code):
    return await client.post("/api/v1/auth/setup", json={"code": code})


async def test_me_reports_setup_then_signed_in(make_client):
    app, c = await make_client()
    assert (await c.get("/api/v1/auth/me")).json() == {"state": "setup", "user": None}
    r = await _setup(c, app.state.setup.code)
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "signed_in"
    assert body["user"] == {"id": body["user"]["id"], "name": "Setup admin", "email": None,
                            "is_admin": True}  # fmt: skip
    assert (await c.get("/api/v1/auth/me")).json() == body


async def test_setup_code_is_logged_in_the_documented_format(data_dir, caplog):
    from whatsit.main import create_app

    app = create_app(**layout(data_dir), static_dir=None)
    with caplog.at_level(logging.INFO, logger="whatsit"):
        async with app.router.lifespan_context(app):
            code = app.state.setup.code
    assert CODE_RE.match(code)
    assert f"Setup code: {code}" in [r.getMessage() for r in caplog.records]


async def test_setup_code_works_once(make_client):
    app, c = await make_client()
    code = app.state.setup.code
    assert (await _setup(c, code)).status_code == 200
    async with new_client(app) as other:
        r = await _setup(other, code)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "setup_unavailable"


async def test_five_wrong_codes_lock_setup(make_client):
    app, c = await make_client()
    for _ in range(5):
        r = await _setup(c, "WRONG-WRONG-WRONG")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "invalid_setup_code"
    r = await _setup(c, app.state.setup.code)
    assert r.status_code == 403
    assert (await c.get("/api/v1/auth/me")).json()["state"] == "setup"


async def test_four_wrong_codes_do_not_lock(make_client):
    app, c = await make_client()
    for _ in range(4):
        await _setup(c, "nope")
    assert (await _setup(c, app.state.setup.code)).status_code == 200


async def test_code_is_new_each_start(data_dir):
    from whatsit.main import create_app

    codes = []
    for _ in range(2):
        app = create_app(**layout(data_dir), static_dir=None)
        async with app.router.lifespan_context(app):
            codes.append(app.state.setup.code)
    assert codes[0] != codes[1]


async def test_setup_code_gone_after_oidc_active(activate, idp):
    app, c = await activate(idp)
    code = app.state.setup.code
    async with new_client(app) as other:
        r = await _setup(other, code)
        assert r.status_code == 403
        assert (await other.get("/api/v1/auth/me")).json() == {"state": "signed_out", "user": None}


async def test_old_session_invalid_after_activation(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": "https://whatsit.example.com"})
    await _setup(c, app.state.setup.code)
    old_cookie = c.cookies[session.COOKIE]
    r = await idp.run_test_login(c)
    assert r.headers["location"] == "/settings?oidc_test=ok"
    async with new_client(app, cookies={session.COOKIE: old_cookie}) as other:
        assert (await other.get("/api/v1/auth/me")).json()["state"] == "signed_out"


async def test_setup_user_rejected_even_with_valid_signature_after_activation(activate, idp):
    app, c = await activate(idp)
    row = await app.state.db.fetchone("SELECT id FROM users WHERE issuer = 'local'")
    cookie = session_cookie(app, row["id"])  # signed with the new secret
    async with new_client(app, cookies={session.COOKIE: cookie}) as other:
        assert (await other.get("/api/v1/auth/me")).json()["state"] == "signed_out"
