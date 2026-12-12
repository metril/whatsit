import json
import logging

import httpx
import pytest
import respx
from conftest import login_as

SECRETS = {
    "labelmaker_key": "sekret-lm",
    "anthropic_key": "sekret-an",
    "openai_key": "sekret-oa",
    "gemini_key": "sekret-ge",
    "compat_key": "sekret-co",
}


@pytest.fixture
async def admin(make_client):
    app, c = await make_client()
    await login_as(c, admin=True)
    return app, c


async def test_settings_require_admin(make_client):
    app, c = await make_client()
    for method, path in (("GET", "/api/v1/settings"), ("PUT", "/api/v1/settings"),
                         ("POST", "/api/v1/settings/test/openai")):  # fmt: skip
        assert (await c.request(method, path, json={})).status_code == 401
    await login_as(c, admin=False)
    for method, path in (("GET", "/api/v1/settings"), ("PUT", "/api/v1/settings"),
                         ("POST", "/api/v1/settings/test/openai")):  # fmt: skip
        r = await c.request(method, path, json={})
        assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required")


async def test_settings_default_shape(admin):
    _, c = admin
    body = (await c.get("/api/v1/settings")).json()
    assert body == {
        "public_url": None,
        "oidc": {"issuer": None, "client_id": None, "client_secret": {"set": False},
                 "admin_group": None, "active": False},
        "homebox_url": None, "paperless_url": None,
        "labelmaker_url": None, "labelmaker_key": {"set": False},
        "ai": {"provider": None, "model": None, "monthly_limit_usd": None,
               "anthropic_key": {"set": False}, "openai_key": {"set": False},
               "gemini_key": {"set": False}, "ollama_url": None, "compat_url": None,
               "compat_key": {"set": False}},
    }  # fmt: skip


async def test_settings_never_return_secrets(admin, caplog):
    app, c = admin
    caplog.set_level(logging.DEBUG)
    await app.state.settings.update_internal(
        {"oidc_client_secret": "sekret-oidc", "oidc_issuer": "https://idp.example.com"}
    )
    r = await c.put("/api/v1/settings", json=SECRETS)
    assert r.status_code == 200
    r_get = await c.get("/api/v1/settings")
    session_secret = app.state.settings.get().session_secret
    for resp in (r, r_get):
        for value in [*SECRETS.values(), "sekret-oidc", session_secret]:
            assert value not in resp.text
        body = resp.json()
        assert body["labelmaker_key"] == {"set": True}
        assert body["ai"]["anthropic_key"] == {"set": True}
        assert body["oidc"]["client_secret"] == {"set": True}
        assert "session_secret" not in resp.text
    assert not any(v in caplog.text for v in SECRETS.values())


async def test_put_partial_and_null_clears(admin):
    _, c = admin
    r = await c.put(
        "/api/v1/settings", json={"homebox_url": "https://hb.example.com/", "ai_provider": "openai"}
    )
    assert (
        r.json()["homebox_url"] == "https://hb.example.com"
        and r.json()["ai"]["provider"] == "openai"
    )
    r = await c.put("/api/v1/settings", json={"homebox_url": None})
    assert r.json()["homebox_url"] is None and r.json()["ai"]["provider"] == "openai"


async def test_oidc_fields_not_settable_by_put(admin):
    app, c = admin
    for key in ("oidc_issuer", "oidc_client_secret", "oidc_active", "session_secret", "oidc"):
        r = await c.put("/api/v1/settings", json={key: "x"})
        assert (r.status_code, r.json()["error"]["code"]) == (422, "validation_error")
    assert app.state.settings.get().oidc_issuer is None


async def test_failed_put_changes_nothing_including_tokens(admin):
    app, c = admin
    await app.state.settings.update({"homebox_url": "https://hb.example.com", "ai_model": "m1"})
    await _store_token(app, "homebox", "tok")
    bad = {"homebox_url": "https://other.example.com", "ai_model": "m2", "ollama_url": "ftp://bad"}
    r = await c.put("/api/v1/settings", json=bad)
    assert r.status_code == 422
    v = app.state.settings.get()
    assert (v.homebox_url, v.ai_model) == ("https://hb.example.com", "m1")
    assert await _token_of(app, "homebox") is not None


async def _store_token(app, service, token, account="acct"):
    box = app.state.box
    await app.state.db.execute(
        f"UPDATE users SET {service}_token = ?, {service}_account = ?",
        (box.encrypt(token), account),
    )


async def _token_of(app, service):
    rows = await app.state.db.fetchall(
        f"SELECT {service}_token AS t, {service}_account AS a FROM users"
    )
    return [(r["t"], r["a"]) for r in rows if r["t"] is not None] or None


@pytest.mark.parametrize("service", ["homebox", "paperless"])
async def test_server_change_clears_every_users_token(admin, service):
    app, c = admin
    other = await _make_user(app)  # a second account that is connected too
    await c.put("/api/v1/settings", json={f"{service}_url": "https://one.example.com"})
    await _store_token(app, service, "tok")
    # Trailing slash only: the same server, nothing is cleared.
    await c.put("/api/v1/settings", json={f"{service}_url": "https://one.example.com/"})
    assert len(await _token_of(app, service)) == 2
    # A different server: a token must never be sent to a server its owner did not connect to.
    r = await c.put("/api/v1/settings", json={f"{service}_url": "https://two.example.com"})
    assert r.status_code == 200
    assert await _token_of(app, service) is None
    assert other


async def test_server_change_clears_only_that_services_tokens(admin):
    app, c = admin
    await c.put("/api/v1/settings", json={"homebox_url": "https://one.example.com"})
    await _store_token(app, "homebox", "t1")
    await _store_token(app, "paperless", "t2")
    await c.put("/api/v1/settings", json={"homebox_url": "https://two.example.com"})
    assert await _token_of(app, "homebox") is None
    assert await _token_of(app, "paperless") is not None


async def _make_user(app):
    from whatsit.users import LOCAL_ISSUER, upsert_user

    return await upsert_user(app.state.db, LOCAL_ISSUER, "second", "Second", None, False)


@pytest.mark.parametrize(
    ("url_key", "secret_key"), [("labelmaker_url", "labelmaker_key"), ("compat_url", "compat_key")]
)
async def test_admin_secret_cleared_when_server_changes(admin, url_key, secret_key):
    app, c = admin
    await c.put("/api/v1/settings", json={url_key: "https://one.example.com", secret_key: "sekret"})
    # Same server (slash only): kept.
    await c.put("/api/v1/settings", json={url_key: "https://one.example.com/"})
    assert getattr(app.state.settings.get(), secret_key) == "sekret"
    # Different server, no new key: dropped.
    r = await c.put("/api/v1/settings", json={url_key: "https://two.example.com"})
    assert getattr(app.state.settings.get(), secret_key) is None
    flat = r.json()["ai"] if url_key == "compat_url" else r.json()
    assert flat[secret_key] == {"set": False}
    # Different server with a new key in the same request: the new key is kept.
    await c.put("/api/v1/settings", json={url_key: "https://three.example.com", secret_key: "new"})
    assert getattr(app.state.settings.get(), secret_key) == "new"


async def test_ollama_server_change_touches_no_key(admin):
    app, c = admin
    await c.put(
        "/api/v1/settings", json={"ollama_url": "https://o1.example.com", "openai_key": "k"}
    )
    await c.put("/api/v1/settings", json={"ollama_url": "https://o2.example.com"})
    assert app.state.settings.get().openai_key == "k"


async def test_first_time_url_keeps_a_key_saved_earlier(admin):
    app, c = admin
    await c.put("/api/v1/settings", json={"labelmaker_key": "sekret"})
    await c.put("/api/v1/settings", json={"labelmaker_url": "https://one.example.com"})
    assert app.state.settings.get().labelmaker_key == "sekret"


# --- test endpoint ---------------------------------------------------------------------------


async def test_test_unknown_service_is_404(admin):
    _, c = admin
    r = await c.post("/api/v1/settings/test/nonsense")
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


async def test_test_missing_settings_is_ok_false(admin):
    _, c = admin
    for service in ("anthropic", "openai", "gemini", "ollama", "openai_compat", "labelmaker"):
        r = await c.post(f"/api/v1/settings/test/{service}")
        assert r.status_code == 200 and r.json()["ok"] is False and r.json()["message"]


async def test_test_uses_saved_values(admin):
    _, c = admin
    await c.put("/api/v1/settings", json={"openai_key": "key-o", "labelmaker_url": "https://lm.example.com",
                                          "labelmaker_key": "key-l"})  # fmt: skip
    with respx.mock() as mock:
        mock.get("https://api.openai.com/v1/models").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "gpt-x"}]})
        )
        mock.get("https://lm.example.com/api/v1/label-types").mock(
            return_value=httpx.Response(200, json=[])
        )
        r = await c.post("/api/v1/settings/test/openai")
        assert r.json() == {"ok": True, "message": r.json()["message"], "models": ["gpt-x"]}
        r = await c.post("/api/v1/settings/test/labelmaker")
        assert r.json()["ok"] is True and r.json().get("models") is None
    assert "key-o" not in json.dumps(r.json())
