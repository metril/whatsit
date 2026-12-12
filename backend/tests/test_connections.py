import httpx
import pytest
import respx
from conftest import login_as, set_oidc_active

HB = "https://homebox.example.com"
PL = "https://paperless.example.com"


def hb_ok(mock, version="0.27.1", name="Alex"):
    mock.get(f"{HB}/api/v1/status").mock(
        return_value=httpx.Response(200, json={"build": {"version": version}})
    )
    return mock.get(f"{HB}/api/v1/users/self").mock(
        return_value=httpx.Response(200, json={"item": {"name": name}})
    )


@pytest.fixture
async def setup(make_client):
    app, c = await make_client()
    await app.state.settings.update({"homebox_url": HB, "paperless_url": PL})
    await set_oidc_active(app)
    user = await login_as(c, admin=False)
    return app, c, user


async def _row(app, user_id=None):
    return await app.state.db.fetchone(
        "SELECT homebox_token, homebox_account, paperless_token, paperless_account "
        "FROM users WHERE id = ?",
        (user_id,),
    )


async def test_connections_require_sign_in(make_client):
    _, c = await make_client()
    for method in ("GET", "PUT", "DELETE"):
        path = "/api/v1/me/connections" + ("" if method == "GET" else "/homebox")
        assert (await c.request(method, path, json={"token": "t"})).status_code == 401


async def test_connections_default_and_server_configured(make_client):
    app, c = await make_client()
    await login_as(c, admin=False)
    empty = {
        "server_configured": False,
        "connected": False,
        "account": None,
        "needs_reconnect": False,
    }
    assert (await c.get("/api/v1/me/connections")).json() == {"homebox": empty, "paperless": empty}
    await app.state.settings.update({"homebox_url": HB})
    body = (await c.get("/api/v1/me/connections")).json()
    assert body["homebox"]["server_configured"] is True and HB not in str(body)


async def test_connection_saved_only_when_valid(setup):
    app, c, user = setup
    with respx.mock() as mock:
        hb_ok(mock)
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "good-tok"})
        assert r.json()["ok"] is True
        row = await _row(app, user.id)
        assert row["homebox_account"] == "Alex"
        assert row["homebox_token"] != "good-tok" and "good-tok" not in row["homebox_token"]
        assert app.state.box.decrypt(row["homebox_token"]) == "good-tok"
        assert "good-tok" not in (await c.get("/api/v1/me/connections")).text
        assert (await c.get("/api/v1/me/connections")).json()["homebox"] == {
            "server_configured": True,
            "connected": True,
            "account": "Alex",
            "needs_reconnect": False,
        }
        # A failing check returns 200 ok=false and leaves the working connection alone.
        mock.get(f"{HB}/api/v1/users/self").mock(return_value=httpx.Response(401, json={}))
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "bad-tok"})
        assert r.status_code == 200 and r.json()["ok"] is False
        row = await _row(app, user.id)
        assert app.state.box.decrypt(row["homebox_token"]) == "good-tok"
        assert row["homebox_account"] == "Alex"


async def test_failed_first_connection_saves_nothing(setup):
    app, c, user = setup
    with respx.mock() as mock:
        mock.get(f"{PL}/api/ui_settings/").mock(return_value=httpx.Response(403, json={}))
        r = await c.put("/api/v1/me/connections/paperless", json={"token": "bad"})
    assert r.json()["ok"] is False
    assert (await _row(app, user.id))["paperless_token"] is None


async def test_paperless_connection_saved(setup):
    app, c, user = setup
    with respx.mock() as mock:
        mock.get(f"{PL}/api/ui_settings/").mock(
            return_value=httpx.Response(200, json={"user": {"username": "sam"}})
        )
        r = await c.put("/api/v1/me/connections/paperless", json={"token": "ptok"})
    assert r.json()["ok"] is True
    row = await _row(app, user.id)
    assert (
        row["paperless_account"] == "sam"
        and app.state.box.decrypt(row["paperless_token"]) == "ptok"
    )


async def test_connections_are_per_user(setup):
    app, a, user_a = setup
    from conftest import new_client

    with respx.mock() as mock:
        hb_ok(mock, name="Alex")
        await a.put("/api/v1/me/connections/homebox", json={"token": "tok-of-a"})
    async with new_client(app) as b:
        user_b = await login_as(b, admin=True)
        assert user_b.id != user_a.id
        # Never shown: B starts unconnected and sees nothing of A's account.
        assert (await b.get("/api/v1/me/connections")).json()["homebox"] == {
            "server_configured": True,
            "connected": False,
            "account": None,
            "needs_reconnect": False,
        }
        with respx.mock() as mock:
            route = hb_ok(mock, name="Bea")
            await b.put("/api/v1/me/connections/homebox", json={"token": "tok-of-b"})
        # Never used: the only token B's request carried is B's own.
        assert [c.request.headers["authorization"] for c in route.calls] == ["Bearer tok-of-b"]
        row_b = await _row(app, user_b.id)
        assert app.state.box.decrypt(row_b["homebox_token"]) == "tok-of-b"
        assert row_b["homebox_account"] == "Bea"
        assert (await b.delete("/api/v1/me/connections/homebox")).status_code == 204
    row_a = await _row(app, user_a.id)  # B's connect and disconnect left A alone
    assert app.state.box.decrypt(row_a["homebox_token"]) == "tok-of-a"
    assert (await a.get("/api/v1/me/connections")).json()["homebox"]["account"] == "Alex"


async def test_disconnect_removes_token(setup):
    app, c, user = setup
    with respx.mock() as mock:
        hb_ok(mock)
        await c.put("/api/v1/me/connections/homebox", json={"token": "t"})
    r = await c.delete("/api/v1/me/connections/homebox")
    assert r.status_code == 204
    row = await _row(app, user.id)
    assert row["homebox_token"] is None and row["homebox_account"] is None
    assert (await c.delete("/api/v1/me/connections/homebox")).status_code == 204


async def test_connect_without_server_url_is_409(make_client):
    app, c = await make_client()
    await set_oidc_active(app)
    await login_as(c, admin=False)
    r = await c.put("/api/v1/me/connections/homebox", json={"token": "t"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "server_not_configured")


async def test_unknown_service_and_bad_body(setup):
    _, c, _ = setup
    assert (await c.put("/api/v1/me/connections/nope", json={"token": "t"})).status_code == 404
    assert (await c.delete("/api/v1/me/connections/nope")).status_code == 404
    for body in ({}, {"token": ""}, {"token": "  "}, {"token": "t", "x": 1}):
        r = await c.put("/api/v1/me/connections/homebox", json=body)
        assert r.status_code == 422


async def test_token_not_saved_if_server_changed_during_check(setup):
    app, c, user = setup

    async def server_moves(request):
        # The admin points Homebox at a different server while the check is in flight.
        await app.state.settings.update({"homebox_url": "https://moved.example.com"})
        return httpx.Response(200, json={"build": {"version": "0.27.1"}})

    with respx.mock() as mock:
        mock.get(f"{HB}/api/v1/status").mock(side_effect=server_moves)
        mock.get(f"{HB}/api/v1/users/self").mock(
            return_value=httpx.Response(200, json={"item": {"name": "Alex"}})
        )
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "tok"})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert (await _row(app, user.id))["homebox_token"] is None


async def test_connect_result_has_no_models_key(setup):
    _, c, _ = setup
    with respx.mock() as mock:
        hb_ok(mock)
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "t"})
    assert set(r.json()) == {"ok", "message"}


async def test_pasted_token_is_trimmed_and_odd_characters_rejected(setup):
    app, c, user = setup
    with respx.mock() as mock:
        route = hb_ok(mock)
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "  tok-1\n"})
        assert r.json()["ok"] is True
        assert route.calls.last.request.headers["authorization"] == "Bearer tok-1"
    assert app.state.box.decrypt((await _row(app, user.id))["homebox_token"]) == "tok-1"
    for bad in ("to\u2019k", "to k", "to\tk", "to\x00k", "to\x7fk"):
        r = await c.put("/api/v1/me/connections/homebox", json={"token": bad})
        assert r.status_code == 422 and bad not in r.text
        assert "ASCII" in r.json()["error"]["message"]


async def test_cancelled_token_save_still_holds_the_lock(setup):
    """A cancelled request must not release the lock while the write is still running."""
    import asyncio

    app, c, user = setup
    store = app.state.settings
    release = asyncio.Event()
    entered = asyncio.Event()

    async def slow():
        entered.set()
        await release.wait()

    task = asyncio.ensure_future(store.run_exclusive(slow))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    ran = []

    async def second():
        ran.append("second")

    other = asyncio.ensure_future(store.run_exclusive(second))
    await asyncio.sleep(0.05)
    assert ran == []  # the first write is still running, so nobody else got the lock
    release.set()
    await other
    assert ran == ["second"] and not store._lock.locked()


@pytest.mark.parametrize("service", ["homebox", "paperless"])
async def test_setup_user_cannot_connect_before_sign_in_is_set_up(make_client, service):
    app, c = await make_client()
    await app.state.settings.update({"homebox_url": HB, "paperless_url": PL})
    await login_as(c, admin=True)  # the setup admin: OIDC is not active yet
    with respx.mock(assert_all_called=False) as mock:
        route = hb_ok(mock)
        r = await c.put(f"/api/v1/me/connections/{service}", json={"token": "tok"})
        assert not route.called  # the token is not even sent to the server
    assert r.status_code == 409
    assert r.json()["error"]["message"] == ("Set up sign-in first, then connect your own account.")
    row = await _row(app, (await c.get("/api/v1/auth/me")).json()["user"]["id"])
    assert row["homebox_token"] is None and row["paperless_token"] is None


async def test_reconnecting_with_no_default_collection_says_so(setup):
    from fake_homebox import FakeHomebox

    app, c, user = setup
    with respx.mock(assert_all_called=False) as mock:
        fake = FakeHomebox(mock)
        fake.keys["orphan-key"] = []
        fake.no_default.add("orphan-key")
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "orphan-key"})
        assert r.json() == {
            "ok": False,
            "message": "Homebox accepted the key, but your default collection no longer exists. "
            "Choose another default in Homebox, then try again.",
        }
        assert (await _row(app, user.id))["homebox_token"] is None
        # a key Homebox really refuses still says so
        r = await c.put("/api/v1/me/connections/homebox", json={"token": "unknown"})
        assert "rejected" in r.json()["message"]
