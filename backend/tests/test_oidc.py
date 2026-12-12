import json
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from conftest import _OTHER_KEY, PUBLIC_URL, new_client

from whatsit import auth, session

CALLBACK = f"{PUBLIC_URL}/api/v1/auth/callback"


async def _me(client):
    return (await client.get("/api/v1/auth/me")).json()


def _cookie_payload(client):
    return session.unsign(
        client.app.state.settings.get().session_secret, client.cookies[session.COOKIE]
    )


async def test_oidc_login_creates_user(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, next="/items", sub="u2", groups=["staff"])
        assert (r.status_code, r.headers["location"]) == (302, "/items")
        me = await _me(c)
    assert me["state"] == "signed_in"
    assert me["user"]["name"] == "Test User" and me["user"]["is_admin"] is False
    row = await app.state.db.fetchone("SELECT issuer FROM users WHERE subject = 'u2'")
    assert row["issuer"] == idp.issuer


async def test_authorize_request_shape(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["scope"] == ["openid profile email"]
    assert q["redirect_uri"] == [CALLBACK]
    assert q["client_id"] == [idp.client_id] and q["nonce"] and q["state"]


async def test_session_holds_only_user_id_and_expiry(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        await c.get("/api/v1/auth/login")  # leaves state and nonce in the session
        r = await idp.login(c)
        assert set(_cookie_payload(c)) == {"uid", "exp"}
    flags = r.headers["set-cookie"].lower()
    assert "httponly" in flags and "samesite=lax" in flags and "secure" in flags
    assert "max-age=43200" in flags


async def test_cookie_not_secure_for_http_public_url(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": "http://whatsit.example.com"})
    r = await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    assert "secure" not in r.headers["set-cookie"].lower()


async def test_session_fixation_old_session_content_is_dropped(activate, idp):
    app, _ = await activate(idp)
    secret = app.state.settings.get().session_secret
    async with new_client(app) as first:
        r = await first.get("/api/v1/auth/login")
        planted = {**_cookie_payload(first), "planted": "attacker"}
    cookies = {session.COOKIE: session.sign(secret, planted)}
    async with new_client(app, cookies=cookies) as c:
        r = await idp.complete(c, r.headers["location"])
    value = r.headers["set-cookie"].split(";")[0].split("=", 1)[1]
    assert set(session.unsign(secret, value)) == {"uid", "exp"}


async def test_bad_signature_rejected(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, signing_key=_OTHER_KEY)
        assert r.headers["location"].startswith("/?sign_in_error=")
        assert (await _me(c))["state"] == "signed_out"


async def test_wrong_nonce_rejected(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, nonce="not-the-nonce")
        assert r.headers["location"].startswith("/?sign_in_error=")
        assert (await _me(c))["state"] == "signed_out"


@pytest.mark.parametrize("claims", [{"aud": "other-client"}, {"aud": "other", "azp": "client-abc"},
                                    {"aud": ["other", "client-abc"], "azp": "other"}])  # fmt: skip
async def test_wrong_audience_rejected(activate, idp, claims):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, **claims)
        assert r.headers["location"].startswith("/?sign_in_error=")
        assert (await _me(c))["state"] == "signed_out"


async def test_wrong_issuer_rejected(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, iss="https://evil.example.com")
        assert r.headers["location"].startswith("/?sign_in_error=")


async def test_missing_id_token_rejected(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, raw_token={"access_token": "a", "token_type": "Bearer"})
        assert r.headers["location"].startswith("/?sign_in_error=")


async def test_callback_with_unknown_state_rejected(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/callback", params={"code": "x", "state": "forged"})
        assert r.headers["location"].startswith("/?sign_in_error=")


async def test_provider_error_detail_is_logged_redacted_and_not_shown(activate, idp, caplog):
    import logging

    import httpx

    app, _ = await activate(idp)
    code = "co de/1+2"
    secret = idp.client_secret
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        detail = f"bad {code} / {quote(code, safe='')} / {secret} / {quote(secret, safe='')}"
        idp.token_route.mock(
            return_value=httpx.Response(
                400, json={"error": "invalid_grant", "error_description": detail}
            )
        )
        with caplog.at_level(logging.WARNING, logger="whatsit"):
            r = await c.get("/api/v1/auth/callback", params={"code": code, "state": state})
    assert r.headers["location"] == "/?sign_in_error=failed"
    logged = " ".join(rec.getMessage() for rec in caplog.records)
    assert "invalid_grant" in logged
    for leaked in (code, quote(code, safe=""), quote(code), secret, quote(secret, safe="")):
        assert leaked not in logged


async def test_oidc_test_without_groups_claim_keeps_old_config(activate, idp, make_idp):
    app, c = await activate(idp)
    other = make_idp("https://idp2.example.com")
    r = await other.start_test(c)
    r = await other.complete(c, r.json()["authorize_url"], groups=None)
    loc = r.headers["location"]
    assert loc.startswith("/settings?oidc_test=error&message=") and "groups" in loc
    values = app.state.settings.get()
    assert values.oidc_issuer == idp.issuer and values.oidc_active is True
    assert (await _me(c))["state"] == "signed_in"


async def test_oidc_test_without_groups_in_setup_stays_in_setup(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.run_test_login(c, groups=None)
    assert "oidc_test=error" in r.headers["location"] and "groups" in r.headers["location"]
    assert not app.state.settings.get().oidc_active
    assert (await _me(c))["user"]["name"] == "Setup admin"


async def test_groups_read_from_userinfo_when_not_in_token(make_client, idp):
    import httpx

    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    idp.userinfo_route.mock(
        return_value=httpx.Response(200, json={"sub": "user-1", "groups": ["admins"]})
    )
    r = await idp.run_test_login(c, groups=None)
    assert r.headers["location"] == "/settings?oidc_test=ok"


async def test_userinfo_with_other_subject_is_not_trusted(make_client, idp):
    import httpx

    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    idp.userinfo_route.mock(
        return_value=httpx.Response(200, json={"sub": "someone-else", "groups": ["admins"]})
    )
    r = await idp.run_test_login(c, groups=None)
    assert "oidc_test=error" in r.headers["location"]
    assert not app.state.settings.get().oidc_active


async def test_oidc_test_requires_admin_group_membership(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.run_test_login(c, groups=["staff"])
    assert "oidc_test=error" in r.headers["location"] and "admins" in r.headers["location"]
    assert not app.state.settings.get().oidc_active
    assert app.state.settings.get().oidc_issuer is None


async def test_oidc_test_requires_public_url(make_client, idp):
    app, c = await make_client()
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.start_test(c)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "public_url_required"


async def test_oidc_test_forbidden_for_signed_in_non_admin(make_client, idp):
    from conftest import login_as

    app, c = await make_client()
    await login_as(c, admin=False)
    r = await idp.start_test(c)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required")


async def test_oidc_test_needs_admin(make_client, idp):
    _, c = await make_client()
    r = await idp.start_test(c)
    assert r.status_code == 401


async def test_oidc_test_activation_saves_config_and_secret_encrypted(activate, idp):
    app, c = await activate(idp)
    v = app.state.settings.get()
    assert (v.oidc_issuer, v.oidc_client_id, v.oidc_admin_group, v.oidc_active) == (
        idp.issuer, idp.client_id, "admins", True)  # fmt: skip
    assert v.oidc_client_secret == idp.client_secret
    row = await app.state.db.fetchone("SELECT value FROM settings WHERE key='oidc_client_secret'")
    assert idp.client_secret not in row["value"]
    me = await _me(c)
    assert me["state"] == "signed_in" and me["user"]["is_admin"] is True


async def test_test_secret_stays_server_side(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    await idp.start_test(c)
    assert idp.client_secret not in json.dumps(_cookie_payload(c))
    assert idp.client_secret not in c.cookies[session.COOKIE]


async def test_pending_test_login_expires_after_ten_minutes(make_client, idp, monkeypatch):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.start_test(c)
    real = auth._monotonic
    monkeypatch.setattr(auth, "_monotonic", lambda: real() + 601)
    r = await idp.complete(c, r.json()["authorize_url"])
    assert "oidc_test=error" in r.headers["location"]
    assert not app.state.settings.get().oidc_active


async def test_admin_lost_when_removed_from_group(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        await idp.login(c, sub="u2", groups=["admins"])
        assert (await _me(c))["user"]["is_admin"] is True
        await idp.login(c, sub="u2", groups=[])
        assert (await _me(c))["user"]["is_admin"] is False


async def test_session_expires_after_12_hours(activate, idp, monkeypatch):
    app, c = await activate(idp)
    start = session.now()
    monkeypatch.setattr(session, "now", lambda: start + 12 * 3600 - 5)
    assert (await _me(c))["state"] == "signed_in"
    monkeypatch.setattr(session, "now", lambda: start + 12 * 3600 + 5)
    assert (await _me(c))["state"] == "signed_out"
    assert (await c.post("/api/v1/auth/logout")).status_code == 401


async def test_host_header_does_not_change_redirect_uri(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        forged = {"Host": "evil.example.com", "X-Forwarded-Host": "evil.example.com"}
        r = await c.get("/api/v1/auth/login", headers=forged)
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["redirect_uri"] == [CALLBACK]


async def test_host_header_does_not_change_test_redirect_uri(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await c.post("/api/v1/auth/oidc-test", headers={"Host": "evil.example.com"},
                     json={"issuer": idp.issuer, "client_id": "client-abc",
                           "client_secret": "s", "admin_group": "admins"})  # fmt: skip
    q = parse_qs(urlsplit(r.json()["authorize_url"]).query)
    assert q["redirect_uri"] == [CALLBACK]


@pytest.mark.parametrize("bad", ["//evil.example.com", "/\\evil.example.com",
                                 "https://evil.example.com", "/a\nb", "x"])  # fmt: skip
async def test_open_redirect_blocked(activate, idp, bad):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, next=bad)
    assert r.headers["location"] == "/"


async def test_safe_next_path_values():
    assert auth.safe_next_path("/items?x=1") == "/items?x=1"
    assert auth.safe_next_path(None) == "/"


async def test_login_requires_active_oidc(make_client):
    _, c = await make_client()
    r = await c.get("/api/v1/auth/login")
    assert (r.status_code, r.headers["location"]) == (302, "/")


async def test_issuer_with_trailing_slash(make_client, make_idp):
    idp = make_idp("https://idp.example.com/tenant/")
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.run_test_login(c)
    assert r.headers["location"] == "/settings?oidc_test=ok"
    assert app.state.settings.get().oidc_issuer == "https://idp.example.com/tenant/"
    assert idp.discovery.calls.last.request.url == (
        "https://idp.example.com/tenant/.well-known/openid-configuration"
    )
    async with new_client(app) as other:
        r = await idp.login(other, sub="u9")
        assert r.status_code == 302 and (await _me(other))["state"] == "signed_in"
    row = await app.state.db.fetchone("SELECT issuer FROM users WHERE subject='u9'")
    assert row["issuer"] == "https://idp.example.com/tenant/"


async def test_discovery_issuer_must_match_configured_issuer(make_client, make_idp):
    import httpx

    idp = make_idp("https://idp.example.com")
    doc = {
        "issuer": "https://other.example.com",
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
        "jwks_uri": "https://idp.example.com/jwks",
    }
    idp.discovery.mock(return_value=httpx.Response(200, json=doc))
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.start_test(c)
    assert r.status_code == 502


async def test_logout(activate, idp):
    app, c = await activate(idp)
    assert (await c.post("/api/v1/auth/logout")).status_code == 204
    assert (await _me(c))["state"] == "signed_out"


def test_sign_in_failure_log_cannot_forge_lines(caplog):
    import logging

    from whatsit.auth import _sign_in_failed

    with caplog.at_level(logging.WARNING, logger="whatsit"):
        _sign_in_failed("failed", "boom\nWARNING forged line\r\x1b[2J")
    message = caplog.records[-1].getMessage()
    assert "\n" not in message and "\r" not in message and "\x1b" not in message
    assert "forged line" in message  # still readable, just escaped


async def test_callback_while_oidc_inactive_redirects_home(make_client):
    _, c = await make_client()
    r = await c.get("/api/v1/auth/callback", params={"code": "x", "state": "y"})
    assert (r.status_code, r.headers["location"]) == (302, "/")


async def test_client_secret_may_contain_spaces_and_printable_ascii(make_client, make_idp):
    import base64

    idp = make_idp()
    idp.client_secret = "s3 cr:et & ~!x"
    app, client = await make_client()
    await app.state.settings.update({"public_url": "https://whatsit.example.com"})
    r = await client.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    assert r.status_code == 200
    r = await idp.run_test_login(client)
    assert r.headers["location"] == "/settings?oidc_test=ok"
    assert app.state.settings.get().oidc_client_secret == idp.client_secret
    sent = idp.token_route.calls.last.request.headers["authorization"]
    assert base64.b64decode(sent.removeprefix("Basic ")).decode() == (
        f"{idp.client_id}:{idp.client_secret}"
    )
    row = await app.state.db.fetchone("SELECT value FROM settings WHERE key='oidc_client_secret'")
    assert "cr:et" not in row["value"]
    assert "cr:et" not in (await client.get("/api/v1/settings")).text


async def test_client_secret_is_trimmed_and_controls_refused(make_client, idp):
    app, client = await make_client()
    await app.state.settings.update({"public_url": "https://whatsit.example.com"})
    await client.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    for bad, ok in (("  a b  ", True), ("a\tb", False), ("a\nb", False), ("   ", False),
                    ("a’b", False)):  # fmt: skip
        r = await idp.start_test(client, client_secret=bad)
        assert (r.status_code == 200) is ok, bad
        if not ok:
            assert r.status_code == 422 and (not bad.strip() or bad.strip() not in r.text)


async def test_authorization_code_flow_uses_pkce_s256(activate, idp):
    import base64
    import hashlib

    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        q = parse_qs(urlsplit(r.headers["location"]).query)
        assert q["code_challenge_method"] == ["S256"] and q["code_challenge"]
        await idp.complete(c, r.headers["location"])
    sent = parse_qs(idp.token_route.calls.last.request.content.decode())
    digest = hashlib.sha256(sent["code_verifier"][0].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == q["code_challenge"][0]


async def test_test_login_uses_pkce_too(make_client, idp):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    r = await idp.start_test(c)
    q = parse_qs(urlsplit(r.json()["authorize_url"]).query)
    assert q["code_challenge_method"] == ["S256"]


async def _start_with_doc(make_client, make_idp, **doc):
    idp = make_idp()
    idp.doc.update(doc)
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    return await idp.start_test(c)


async def test_issuer_mismatch_message_names_the_provider_value_safely(make_client, make_idp):
    r = await _start_with_doc(make_client, make_idp, issuer="https://other.example.com\n\x1b[2J")
    message = r.json()["error"]["message"]
    assert r.status_code == 502
    assert "https://other.example.com" in message
    assert "\n" not in message and "\x1b" not in message


async def test_issuer_mismatch_message_is_length_limited(make_client, make_idp):
    r = await _start_with_doc(make_client, make_idp, issuer="https://x.example.com/" + "a" * 5000)
    assert 0 < len(r.json()["error"]["message"]) < 400


@pytest.mark.parametrize(
    "endpoint", ["javascript:alert(1)", "ftp://idp.example.com/a", "/authorize"]
)
async def test_authorization_endpoint_must_be_http_or_https(make_client, make_idp, endpoint):
    r = await _start_with_doc(make_client, make_idp, authorization_endpoint=endpoint)
    assert r.status_code == 502
    assert "authorization_endpoint" in r.json()["error"]["message"]


@pytest.mark.parametrize(
    "claims",
    [
        {"email": {"a": 1}},
        {"email": ["x@example.com"]},
        {"email": "a\x00b@example.com"},
        {"email": 12},
        {"name": {"first": "x"}},
        {"name": ["a"]},
    ],
)
async def test_odd_email_and_name_claims_do_not_break_sign_in(activate, idp, claims):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, sub="odd", groups=["staff"], **claims)
        assert r.status_code == 302 and r.headers["location"] == "/"
        me = await _me(c)
    assert me["state"] == "signed_in"
    user = me["user"]
    assert user["email"] == (None if "email" in claims else "test@example.com")
    assert isinstance(user["name"], str) and user["name"]
    user["name"].encode("utf-8")


async def test_good_email_and_name_are_kept(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        await idp.login(c, sub="fine", groups=["staff"], email="a@example.com", name="Ann Lee")
        user = (await _me(c))["user"]
    assert (user["name"], user["email"]) == ("Ann Lee", "a@example.com")


@pytest.mark.parametrize("value", ["bad\ud800", "a\x00b", "x\ny", 5, {"a": 1}, None, "  "])
def test_clean_text_drops_what_is_not_valid_text(value):
    from whatsit.oidc import clean_text

    assert clean_text(value, 100) is None


def test_clean_text_trims_and_limits():
    from whatsit.oidc import clean_text

    assert clean_text("  Ann Lee ", 100) == "Ann Lee"
    assert clean_text("a" * 500, 100) == "a" * 100
