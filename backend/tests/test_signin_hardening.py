import asyncio
import dataclasses
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import PUBLIC_URL, new_client
from fastapi import APIRouter, Request

from whatsit import session
from whatsit.auth import SetupState


def _nonce(url):
    return parse_qs(urlsplit(url).query)["nonce"][0]


async def _me(client):
    return (await client.get("/api/v1/auth/me")).json()


async def _setup_signed_in(make_client):
    app, c = await make_client()
    await app.state.settings.update({"public_url": PUBLIC_URL})
    await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    return app, c


# 1. signing algorithms


@pytest.mark.parametrize("alg", ["none", "HS256"])
async def test_forged_token_rejected_even_when_provider_advertises_its_alg(activate, idp, alg):
    app, _ = await activate(idp)
    idp.doc["id_token_signing_alg_values_supported"] = ["none", "HS256", "RS256"]
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        raw = {"access_token": "a", "token_type": "Bearer",
               "id_token": idp.forged_token(alg, _nonce(r.headers["location"]))}  # fmt: skip
        r = await idp.complete(c, r.headers["location"], raw_token=raw)
        assert r.headers["location"].startswith("/?sign_in_error=")
        assert (await _me(c))["state"] == "signed_out"


async def test_provider_with_only_unsupported_algs_fails_clearly(activate, idp):
    app, _ = await activate(idp)
    idp.doc["id_token_signing_alg_values_supported"] = ["none", "HS256"]
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
    assert r.headers["location"] == "/?sign_in_error=unavailable"


async def test_unadvertised_algs_default_to_rs256(activate, idp):
    app, _ = await activate(idp)
    del idp.doc["id_token_signing_alg_values_supported"]
    async with new_client(app) as c:
        r = await idp.login(c)
        assert r.headers["location"] == "/"


# 2. stale authority


async def test_admin_who_lost_admin_cannot_finish_a_test_login(activate, idp, make_idp):
    app, c = await activate(idp)
    other = make_idp("https://idp2.example.com")
    r = await other.start_test(c)
    await app.state.db.execute("UPDATE users SET is_admin = 0")
    r = await other.complete(c, r.json()["authorize_url"])
    assert "oidc_test=error" in r.headers["location"]
    assert app.state.settings.get().oidc_issuer == idp.issuer


async def test_session_that_changed_user_cannot_finish_a_test_login(activate, idp, make_idp):
    app, c = await activate(idp)
    other = make_idp("https://idp2.example.com")
    r = await other.start_test(c)
    async with new_client(app) as second:
        await idp.login(second, sub="u2", groups=["admins"])  # another admin
        second_id = _cookie(app, second)["uid"]
    mine = _cookie(app, c)
    assert second_id != mine["uid"]
    swapped = {**mine, "uid": second_id}  # same test and state, different person
    secret = app.state.settings.get().session_secret
    async with new_client(app, cookies={session.COOKIE: session.sign(secret, swapped)}) as c2:
        r = await other.complete(c2, r.json()["authorize_url"])
    assert "oidc_test=error" in r.headers["location"]
    assert app.state.settings.get().oidc_issuer == idp.issuer


def _cookie(app, client):
    return session.unsign(app.state.settings.get().session_secret, client.cookies[session.COOKIE])


async def test_request_in_flight_during_activation_gets_no_new_cookie(make_client):
    entered, release = asyncio.Event(), asyncio.Event()
    router = APIRouter()

    @router.get("/api/v1/_slow")
    async def slow(request: Request):
        entered.set()
        await release.wait()
        request.session["touched"] = 1
        return {}

    from conftest import login_as

    app, c = await make_client(routers=(router,))
    await login_as(c, admin=True)
    task = asyncio.create_task(c.get("/api/v1/_slow"))
    await entered.wait()
    await app.state.settings.update_internal({"session_secret": "rotated-secret"})
    release.set()
    r = await task
    assert "set-cookie" not in r.headers


async def test_callback_started_before_config_change_does_not_sign_in(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        nonce = _nonce(r.headers["location"])
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]

        def exchange(request):
            store = app.state.settings
            store._values = dataclasses.replace(store._values, oidc_admin_group="someone-else")
            body = {"access_token": "a", "token_type": "Bearer", "id_token": idp.id_token(nonce)}
            return httpx.Response(200, json=body)

        idp.token_route.mock(side_effect=exchange)
        r = await c.get("/api/v1/auth/callback", params={"code": "c", "state": state})
        assert r.headers["location"].startswith("/?sign_in_error=")
        assert (await _me(c))["state"] == "signed_out"


async def test_two_concurrent_activations_one_wins(make_client, make_idp):
    app, c = await _setup_signed_in(make_client)
    a, b = make_idp("https://a.example.com"), make_idp("https://b.example.com")
    async with new_client(app, cookies={session.COOKIE: c.cookies[session.COOKIE]}) as c2:
        ra = await a.start_test(c)
        rb = await b.start_test(c2)
        done = await asyncio.gather(
            a.complete(c, ra.json()["authorize_url"]), b.complete(c2, rb.json()["authorize_url"])
        )
    results = sorted(r.headers["location"].split("&")[0] for r in done)
    assert results == ["/settings?oidc_test=error", "/settings?oidc_test=ok"]
    winner = a if "oidc_test=ok" in done[0].headers["location"] else b
    assert app.state.settings.get().oidc_issuer == winner.issuer


async def test_activation_clears_other_pending_tests(make_client, make_idp):
    app, c = await _setup_signed_in(make_client)
    a, b = make_idp("https://a.example.com"), make_idp("https://b.example.com")
    async with new_client(app, cookies={session.COOKIE: c.cookies[session.COOKIE]}) as c2:
        await a.start_test(c)  # left unfinished in another browser
        rb = await b.start_test(c2)
        assert len(app.state.oidc_tests) == 2
        await b.complete(c2, rb.json()["authorize_url"])
    assert app.state.oidc_tests == {}


# 3. saved secret only for the saved issuer and client


async def test_saved_secret_not_reused_for_another_issuer_or_client(activate, idp, make_idp):
    app, c = await activate(idp)
    other = make_idp("https://idp2.example.com")
    r = await other.start_test(c, client_secret=None)
    assert r.status_code == 422 and "client_secret" in r.json()["error"]["message"]
    r = await idp.start_test(c, client_secret=None, client_id="different")
    assert r.status_code == 422
    assert not [x for x in other.mock.calls if "idp2" in str(x.request.url)]
    r = await idp.start_test(c, client_secret=None)
    assert r.status_code == 200


# 7. odd discovery documents


@pytest.mark.parametrize("doc", [[], "text", {"issuer": "https://idp.example.com"}])
async def test_bad_discovery_document_is_a_502(make_client, idp, doc):
    app, c = await _setup_signed_in(make_client)
    idp.doc = doc  # not even a dict, or missing the endpoints
    r = await idp.start_test(c)
    assert r.status_code == 502 and r.json()["error"]["code"] == "oidc_unavailable"


# 8. unencodable setup codes


async def test_unencodable_setup_code_counts_as_a_wrong_try(make_client):
    app, c = await make_client()
    for _ in range(5):
        r = await c.post(
            "/api/v1/auth/setup",
            content=b'{"code": "\\ud800"}',
            headers={"content-type": "application/json"},
        )
        assert r.status_code == 401
    assert (
        await c.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
    ).status_code == 403


def test_setup_state_survives_surrogates():
    state = SetupState()
    assert state.attempt("\ud800") is False and state.failures == 1


# 9. state before anything else


async def test_forged_callback_cannot_cancel_a_test_or_inject_text(make_client, idp):
    app, c = await _setup_signed_in(make_client)
    r = await idp.start_test(c)
    forged = await c.get(
        "/api/v1/auth/callback",
        params={"error": "access_denied", "error_description": "EVIL-TEXT", "state": "bogus"},
    )
    assert "oidc_test=error" in forged.headers["location"]
    assert "EVIL-TEXT" not in forged.headers["location"]
    ok = await idp.complete(c, r.json()["authorize_url"])
    assert ok.headers["location"] == "/settings?oidc_test=ok"


async def test_forged_regular_callback_text_not_shown(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get(
            "/api/v1/auth/callback",
            params={"error": "x", "error_description": "EVIL", "state": "s"},
        )
    assert (
        r.headers["location"].startswith("/?sign_in_error=") and "EVIL" not in r.headers["location"]
    )


# 10. failed sign-in is a redirect


async def test_failed_sign_in_redirects_with_message(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await idp.login(c, nonce="wrong")
    assert r.status_code == 302
    query = parse_qs(urlsplit(r.headers["location"]).query)
    assert urlsplit(r.headers["location"]).path == "/"
    assert query == {"sign_in_error": ["failed"]}


# round 2


def _slow_finish(monkeypatch, entered, release, code="slow"):
    """Hold the callback whose code is `code` right after the provider exchange."""
    from whatsit import oidc

    real = oidc.finish

    async def finish(client, request, *args):
        result = await real(client, request, *args)  # the provider has answered by now
        if request.query_params.get("code") == code:
            entered.set()
            await release.wait()
        return result

    monkeypatch.setattr(oidc, "finish", finish)


async def test_test_callback_waiting_on_provider_cannot_override_a_newer_activation(
    activate, idp, monkeypatch
):
    app, owner = await activate(idp)  # owner activated with group "admins"
    async with new_client(app) as u2:
        await idp.login(u2, sub="u2", groups=["admins"])  # admin through the old group
        r = await idp.start_test(u2)
        entered, release = asyncio.Event(), asyncio.Event()
        _slow_finish(monkeypatch, entered, release)
        waiting = asyncio.create_task(idp.complete(u2, r.json()["authorize_url"], code="slow"))
        await entered.wait()
        r = await idp.start_test(owner, admin_group="newadmins")
        done = await idp.complete(owner, r.json()["authorize_url"], groups=["newadmins"])
        assert done.headers["location"] == "/settings?oidc_test=ok"
        release.set()
        late = await waiting
    assert "oidc_test=error" in late.headers["location"]
    values = app.state.settings.get()
    assert values.oidc_admin_group == "newadmins"
    assert (await _me(owner))["state"] == "signed_in"


async def test_regular_sign_in_across_a_reactivation_reports_config_changed(
    activate, idp, monkeypatch
):
    app, owner = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        entered, release = asyncio.Event(), asyncio.Event()
        _slow_finish(monkeypatch, entered, release)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        idp.token_route.mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "a",
                    "token_type": "Bearer",
                    "id_token": idp.id_token(_nonce(r.headers["location"]), sub="u3"),
                },
            )
        )
        waiting = asyncio.create_task(
            c.get("/api/v1/auth/callback", params={"code": "slow", "state": state})
        )
        await entered.wait()
        r = await idp.start_test(owner)  # the same configuration again
        again = await idp.complete(owner, r.json()["authorize_url"])
        assert again.headers["location"] == "/settings?oidc_test=ok"
        release.set()
        late = await waiting
    assert late.headers["location"] == "/?sign_in_error=config_changed"


@pytest.mark.parametrize("case", ["denied", "unavailable", "expired", "failed"])
async def test_sign_in_error_is_a_fixed_code(activate, idp, case):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        params = {"code": "c", "state": state}
        if case == "denied":
            params = {"error": "access_denied", "error_description": "no thanks", "state": state}
        elif case == "unavailable":
            idp.token_route.mock(side_effect=httpx.ConnectError("down"))
        elif case == "expired":
            params["state"] = "unknown"
        else:
            idp.token_route.mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        r = await c.get("/api/v1/auth/callback", params=params)
    assert r.headers["location"] == f"/?sign_in_error={case}"


async def test_login_failures_redirect_instead_of_json(activate, idp):
    app, _ = await activate(idp)
    idp.discovery.mock(return_value=httpx.Response(500))
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
    assert (r.status_code, r.headers["location"]) == (302, "/?sign_in_error=unavailable")


@pytest.mark.parametrize("url", ["https://example.com:99999999", "https://example.com:0x"])
async def test_invalid_port_is_a_validation_error_not_a_500(make_client, idp, url):
    app, c = await _setup_signed_in(make_client)
    r = await idp.start_test(c, issuer=url)
    assert r.status_code == 422
    from whatsit.errors import ApiError

    with pytest.raises(ApiError):
        await app.state.settings.update({"homebox_url": url})


# phase 1a: loose ends


async def test_unparseable_authorization_endpoint_is_explained(make_client, idp):
    app, c = await _setup_signed_in(make_client)
    idp.doc = {**idp.doc, "authorization_endpoint": "http://[bad/a"}
    r = await idp.start_test(c)
    assert r.status_code == 502 and r.json()["error"]["code"] == "oidc_unavailable"
    assert "not an http or https address" in r.json()["error"]["message"]


@pytest.mark.parametrize("endpoint", ["http://[bad/a", "https://example.com:99999999/a"])
async def test_impossible_authorization_endpoints_get_the_same_error(make_client, idp, endpoint):
    app, c = await _setup_signed_in(make_client)
    idp.doc = {**idp.doc, "authorization_endpoint": endpoint}
    r = await idp.start_test(c)
    assert r.status_code == 502 and r.json()["error"]["code"] == "oidc_unavailable"
    assert "not an http or https address" in r.json()["error"]["message"]


async def test_head_on_login_is_405(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        for path in ("/api/v1/auth/login", "/api/v1/auth/callback"):
            r = await c.head(path)
            assert r.status_code == 405 and r.headers["allow"] == "GET", path


async def test_head_on_callback_keeps_pending_sign_in(activate, idp):
    app, _ = await activate(idp)
    async with new_client(app) as c:
        r = await c.get("/api/v1/auth/login")
        url = r.headers["location"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        r = await c.head("/api/v1/auth/callback", params={"code": "c", "state": state})
        assert r.status_code == 405
        r = await idp.complete(c, url)
        assert r.headers["location"] == "/"
        assert (await _me(c))["state"] == "signed_in"
