import asyncio

import pytest
from conftest import age_memberships, connect_other
from fake_homebox import HB

from whatsit.homebox_client import HomeboxClient, HomeboxUnauthorized, HomeboxUnavailable
from whatsit.memberships import FRESH_S, STALE_S


def _clock(hb):
    now = [1000.0]
    hb.app.state.memberships._clock = lambda: now[0]
    return now


async def _rows(app, user_id):
    return await app.state.db.fetchall(
        "SELECT collection_id FROM memberships WHERE user_id = ?", (user_id,)
    )


async def test_connecting_does_not_check_until_asked(hb):
    assert await _rows(hb.app, hb.user.id) == []
    r = await hb.client.get("/api/v1/collections")
    assert r.json() == {"collections": [{"id": hb.collection, "name": "Home"}], "stale": False}
    assert len(await _rows(hb.app, hb.user.id)) == 1


async def test_a_fresh_confirmation_is_trusted(hb):
    await hb.client.get("/api/v1/collections")
    hb.fake.calls.clear()
    await hb.client.get("/api/v1/collections")
    await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert [c[1] for c in hb.fake.calls] == ["/v1/entities/tree"]  # no new check
    await age_memberships(hb.app, FRESH_S + 5)
    hb.fake.calls.clear()
    await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert [c[1] for c in hb.fake.calls][:1] == ["/v1/groups/all"]


async def test_membership_is_per_person(hb):
    other, _ = await connect_other(hb, "bea-key-0002", "Bea's")
    bea_collection = hb.fake.keys["bea-key-0002"][0]["id"]
    await hb.client.get("/api/v1/collections")
    hb.fake.calls.clear()
    # B asks for A's collection: reads and writes are both 404, and A's collection is never
    # sent to Homebox with B's key.
    r = await other.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = await other.post(f"/api/v1/collections/{hb.collection}/places", json={"name": "Shed"})
    assert r.status_code == 404
    assert not [c for c in hb.fake.calls_with("bea-key-0002") if c[3] == hb.collection]
    assert hb.fake.posts == []
    # and each sees only their own list
    assert [c["name"] for c in (await other.get("/api/v1/collections")).json()["collections"]] == [
        "Bea's"
    ]
    assert (await other.get(f"/api/v1/collections/{bea_collection}/places")).status_code == 200
    assert (await hb.client.get(f"/api/v1/collections/{bea_collection}/places")).status_code == 404
    await other.aclose()


async def test_lost_access_ends_at_next_check(hb):
    await hb.client.get("/api/v1/collections")
    hb.fake.keys[hb.key] = []  # Homebox no longer lists it
    # within ten minutes the last answer is trusted
    assert len((await hb.client.get("/api/v1/collections")).json()["collections"]) == 1
    await age_memberships(hb.app, FRESH_S + 5)
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 404
    assert await _rows(hb.app, hb.user.id) == []
    assert (await hb.client.get("/api/v1/collections")).json()["collections"] == []


async def test_a_403_from_homebox_ends_access_at_once(hb):
    await hb.client.get("/api/v1/collections")
    hb.fake.keys[hb.key] = []  # Homebox refuses the tenant, before the next check is due
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 404
    assert await _rows(hb.app, hb.user.id) == []


async def test_stale_membership_used_when_homebox_down(hb):
    now = _clock(hb)
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, FRESH_S + STALE_S / 2)
    hb.fake.down = True
    r = await hb.client.get("/api/v1/collections")
    assert r.status_code == 200 and r.json()["stale"] is True
    assert r.json()["collections"] == [{"id": hb.collection, "name": "Home"}]
    # the answer is only for who may look; the data itself still needs Homebox
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 503 and r.json()["error"]["code"] == "homebox_unavailable"
    hb.fake.down = False
    now[0] += 31  # a failed check is remembered for 30 s
    r = await hb.client.get("/api/v1/collections")
    assert r.json()["stale"] is False


async def test_stale_membership_expires_after_12_hours(hb):
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, STALE_S + 60)
    hb.fake.down = True
    r = await hb.client.get("/api/v1/collections")
    assert r.status_code == 503 and r.json()["error"]["code"] == "homebox_unavailable"
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 503


async def test_expired_key_keeps_membership_but_asks_to_reconnect(hb):
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, FRESH_S + 5)
    del hb.fake.keys[hb.key]  # Homebox ended the key
    r = await hb.client.get("/api/v1/collections")
    assert r.status_code == 200 and r.json()["stale"] is True
    conn = (await hb.client.get("/api/v1/me/connections")).json()["homebox"]
    assert conn["needs_reconnect"] is True and conn["connected"] is True
    hb.fake.calls.clear()
    r = await hb.client.get(f"/api/v1/collections/{hb.collection}/places")
    assert r.status_code == 409 and r.json()["error"]["code"] == "homebox_reconnect"
    assert hb.fake.calls == []  # a key Homebox refused is not sent again
    assert len(await _rows(hb.app, hb.user.id)) == 1
    # a new key clears it
    hb.fake.keys["new-key-0003"] = [{"id": hb.collection, "name": "Home"}]
    r = await hb.client.put("/api/v1/me/connections/homebox", json={"token": "new-key-0003"})
    assert r.json()["ok"] is True
    conn = (await hb.client.get("/api/v1/me/connections")).json()["homebox"]
    assert conn["needs_reconnect"] is False
    assert (await hb.client.get(f"/api/v1/collections/{hb.collection}/places")).status_code == 200


async def test_old_request_cannot_mark_new_key_rejected(hb):
    old = await hb.app.state.memberships.client(hb.user, hb.collection)
    hb.fake.keys["new-key-0003"] = [{"id": hb.collection, "name": "Home"}]
    del hb.fake.keys[hb.key]
    r = await hb.client.put("/api/v1/me/connections/homebox", json={"token": "new-key-0003"})
    assert r.json()["ok"] is True
    with pytest.raises(HomeboxUnauthorized):  # the old key is refused, after the new one is saved
        await old.places()
    conn = (await hb.client.get("/api/v1/me/connections")).json()["homebox"]
    assert conn["needs_reconnect"] is False
    # while the key that is stored does get marked
    current = await hb.app.state.memberships.client(hb.user, hb.collection)
    del hb.fake.keys["new-key-0003"]
    with pytest.raises(HomeboxUnauthorized):
        await current.places()
    assert (await hb.client.get("/api/v1/me/connections")).json()["homebox"]["needs_reconnect"]


def _gate_collections(monkeypatch):
    """Make the collections check pause after Homebox answered, until released."""
    started, release = asyncio.Event(), asyncio.Event()
    real = HomeboxClient.collections

    async def slow(self):
        result = await real(self)
        started.set()
        await release.wait()
        return result

    monkeypatch.setattr(HomeboxClient, "collections", slow)
    return started, release


async def test_slow_check_with_old_key_cannot_overwrite_a_new_key(hb, monkeypatch):
    started, release = _gate_collections(monkeypatch)
    task = asyncio.ensure_future(hb.client.get("/api/v1/collections"))
    await started.wait()
    # while it waits: the person swaps keys, and the new key sees a different collection
    hb.fake.keys["new-key-0003"] = []
    newer = hb.fake.collection("new-key-0003", "Newer")
    await hb.client.delete("/api/v1/me/connections/homebox")
    r = await hb.client.put("/api/v1/me/connections/homebox", json={"token": "new-key-0003"})
    assert r.json()["ok"] is True
    release.set()
    r = await task
    ids = [c["id"] for c in r.json()["collections"]]
    assert ids == [c["id"] for c in hb.fake.keys["new-key-0003"]] and newer in ids
    assert hb.collection not in ids
    assert {row["collection_id"] for row in await _rows(hb.app, hb.user.id)} == set(ids)


async def test_slow_check_cannot_survive_a_server_change(hb, monkeypatch):
    started, release = _gate_collections(monkeypatch)
    task = asyncio.ensure_future(hb.client.get("/api/v1/collections"))
    await started.wait()
    await hb.app.state.settings.update({"homebox_url": "https://other.example.com"})
    release.set()
    r = await task
    assert r.status_code == 409
    assert await _rows(hb.app, hb.user.id) == []


async def test_one_check_at_a_time_per_person(hb):
    results = await asyncio.gather(*(hb.client.get("/api/v1/collections") for _ in range(4)))
    assert all(r.status_code == 200 for r in results)
    assert len([c for c in hb.fake.calls if c[1] == "/v1/groups/all"]) == 1


async def test_disconnect_and_server_change_forget_memberships(hb):
    other, other_user = await connect_other(hb, "bea-key-0002", "Bea's")
    await hb.client.get("/api/v1/collections")
    await other.get("/api/v1/collections")
    assert await _rows(hb.app, hb.user.id) and await _rows(hb.app, other_user.id)
    assert (await hb.client.delete("/api/v1/me/connections/homebox")).status_code == 204
    assert await _rows(hb.app, hb.user.id) == []
    assert await _rows(hb.app, other_user.id)  # nobody else's
    await hb.app.state.settings.update({"homebox_url": "https://other.example.com"})
    assert await _rows(hb.app, other_user.id) == []
    # same server written another way is not a change
    await other.aclose()


async def test_same_server_written_another_way_keeps_memberships(hb):
    await hb.client.get("/api/v1/collections")
    await hb.app.state.settings.update({"homebox_url": HB.upper().replace("HTTPS", "https") + "/"})
    assert len(await _rows(hb.app, hb.user.id)) == 1


async def test_not_connected_and_no_server(make_client):
    from conftest import login_as, set_oidc_active

    app, c = await make_client()
    await set_oidc_active(app)
    await login_as(c, admin=False)
    r = await c.get("/api/v1/collections")
    assert r.status_code == 409 and r.json()["error"]["code"] == "server_not_configured"
    await app.state.settings.update({"homebox_url": HB})
    r = await c.get("/api/v1/collections")
    assert r.status_code == 409 and r.json()["error"]["code"] == "homebox_reconnect"


async def test_memberships_follow_the_user_when_deleted(hb):
    await hb.client.get("/api/v1/collections")
    await hb.app.state.db.execute("DELETE FROM users WHERE id = ?", (hb.user.id,))
    assert await _rows(hb.app, hb.user.id) == []


async def test_removed_from_the_only_collection_ends_access_at_the_next_check(hb):
    await hb.client.get("/api/v1/collections")
    hb.fake.keys[hb.key] = []  # Homebox now answers 403 to the collections list
    await age_memberships(hb.app, FRESH_S + 5)
    r = await hb.client.get("/api/v1/collections")
    assert r.status_code == 200 and r.json() == {"collections": [], "stale": False}
    assert await _rows(hb.app, hb.user.id) == []
    assert (await hb.client.get(f"/api/v1/collections/{hb.collection}/places")).status_code == 404


async def test_removed_from_the_default_collection_still_lists_the_rest(hb):
    second = hb.fake.collection(hb.key, "Second")
    await hb.client.get("/api/v1/collections")
    hb.fake.keys[hb.key] = [c for c in hb.fake.keys[hb.key] if c["id"] == second]
    hb.fake.no_default.add(hb.key)
    await age_memberships(hb.app, FRESH_S + 5)
    r = await hb.client.get("/api/v1/collections")
    assert r.json() == {"collections": [{"id": second, "name": "Second"}], "stale": False}
    assert [row["collection_id"] for row in await _rows(hb.app, hb.user.id)] == [second]


async def test_a_refusal_followed_by_an_outage_is_not_removal(hb):
    await hb.client.get("/api/v1/collections")
    hb.fake.no_default.add(hb.key)
    hb.fake.tenant_retry_down = True
    await age_memberships(hb.app, FRESH_S + 5)
    r = await hb.client.get("/api/v1/collections")
    assert r.status_code == 200 and r.json()["stale"] is True
    assert len(await _rows(hb.app, hb.user.id)) == 1


async def test_a_new_member_does_not_wait_ten_minutes(hb):
    await hb.client.get("/api/v1/collections")
    added = hb.fake.collection(hb.key, "Added")
    r = await hb.client.get(f"/api/v1/collections/{added}/places")
    assert r.status_code == 404  # checked a moment ago: not asked again
    await age_memberships(hb.app, 31)
    assert (await hb.client.get(f"/api/v1/collections/{added}/places")).status_code == 200
    # the list is asked again after 30 s too
    again = hb.fake.collection(hb.key, "Again")
    await age_memberships(hb.app, 31)
    names = [c["name"] for c in (await hb.client.get("/api/v1/collections")).json()["collections"]]
    assert "Again" in names and again


async def test_a_confirmation_from_the_future_is_not_fresh(hb):
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, -3600)  # the clock was moved back
    hb.fake.calls.clear()
    await hb.client.get("/api/v1/collections")
    assert [c[1] for c in hb.fake.calls] == ["/v1/groups/all"]


async def test_a_failed_check_is_remembered_for_30_seconds(hb):
    now = _clock(hb)
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, FRESH_S + 5)
    hb.fake.down = True
    assert (await hb.client.get("/api/v1/collections")).json()["stale"] is True
    hb.fake.calls.clear()
    for _ in range(3):
        assert (await hb.client.get("/api/v1/collections")).json()["stale"] is True
    assert hb.fake.calls == []  # no new waits on a Homebox that is down
    now[0] += 31
    await hb.client.get("/api/v1/collections")
    assert len(hb.fake.calls) == 1
    # a new key is a new start
    hb.fake.calls.clear()
    hb.fake.down = False
    hb.fake.keys["new-key-0003"] = [{"id": hb.collection, "name": "Home"}]
    await hb.client.put("/api/v1/me/connections/homebox", json={"token": "new-key-0003"})
    hb.fake.down = True
    hb.fake.calls.clear()
    await hb.client.get("/api/v1/collections")
    assert len([c for c in hb.fake.calls if c[1] == "/v1/groups/all"]) == 1


async def test_waiting_requests_do_not_each_wait_for_a_hung_homebox(hb):
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, FRESH_S + 5)
    hb.fake.down = True
    hb.fake.calls.clear()
    results = await asyncio.gather(*(hb.client.get("/api/v1/collections") for _ in range(5)))
    assert all(r.json()["stale"] for r in results)
    assert len([c for c in hb.fake.calls if c[1] == "/v1/groups/all"]) == 1


async def _blocked_by_settings_lock(hb, make_request):
    """The request must queue on the settings lock while held, and finish once it is let go."""
    gate = asyncio.Event()
    started = asyncio.Event()

    async def hold():
        started.set()
        await gate.wait()

    lock = hb.app.state.settings._lock
    holder = asyncio.ensure_future(hb.app.state.settings.run_exclusive(hold))
    await started.wait()
    task = asyncio.ensure_future(make_request())

    async def queued():
        while not lock._waiters:  # someone is waiting for the lock
            await asyncio.sleep(0)

    await asyncio.wait_for(queued(), 5)
    waited = not task.done()
    gate.set()
    await holder
    return waited, await task


async def test_saving_a_check_waits_for_the_settings_lock(hb):
    waited, r = await _blocked_by_settings_lock(hb, lambda: hb.client.get("/api/v1/collections"))
    assert waited and r.status_code == 200


async def test_disconnect_waits_for_the_settings_lock(hb):
    waited, r = await _blocked_by_settings_lock(
        hb, lambda: hb.client.delete("/api/v1/me/connections/homebox")
    )
    assert waited and r.status_code == 204


class _Gate:
    """Pauses the first collections check, then lets it fail the way the test wants."""

    def __init__(self, monkeypatch, fail):
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.first = True
        real = HomeboxClient.collections
        gate = self

        async def collections(client, via=None):
            if gate.first:
                gate.first = False
                gate.started.set()
                await gate.release.wait()
                raise fail
            return await real(client, via)

        monkeypatch.setattr(HomeboxClient, "collections", collections)


_FAILS = {
    "timeout": HomeboxUnavailable("timed out"),
    "refused": HomeboxUnauthorized("refused"),
}


@pytest.mark.parametrize("fail", list(_FAILS))
@pytest.mark.parametrize("change", ["disconnect", "key swap", "server change"])
async def test_a_failed_check_does_not_use_rows_after_the_account_changed(
    hb, monkeypatch, fail, change
):
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, FRESH_S + 5)
    gate = _Gate(monkeypatch, _FAILS[fail])
    task = asyncio.ensure_future(hb.client.get("/api/v1/collections"))
    await gate.started.wait()
    if change == "disconnect":
        await hb.client.delete("/api/v1/me/connections/homebox")
    elif change == "key swap":
        newer = (
            hb.fake.collection("new-key-0003", "Newer") if "new-key-0003" in hb.fake.keys else None
        )
        if newer is None:
            hb.fake.keys["new-key-0003"] = []
            newer = hb.fake.collection("new-key-0003", "Newer")
        await hb.client.delete("/api/v1/me/connections/homebox")
        await hb.client.put("/api/v1/me/connections/homebox", json={"token": "new-key-0003"})
    else:
        await hb.app.state.settings.update({"homebox_url": "https://other.example.com"})
    gate.release.set()
    r = await task
    if change == "key swap":
        assert r.status_code == 200 and r.json()["stale"] is False
        assert [c["id"] for c in r.json()["collections"]] == [newer]
    else:
        assert r.status_code == 409, r.text  # never the old key's rows
        assert await _rows(hb.app, hb.user.id) == []


async def test_a_person_with_no_collections_costs_one_call(hb):
    hb.fake.keys[hb.key] = []
    other = "00000000-0000-0000-0000-00000000aaaa"
    hb.fake.calls.clear()
    now = _clock(hb)
    for _ in range(2):
        assert (await hb.client.get(f"/api/v1/collections/{other}/places")).status_code == 404
    assert len([c for c in hb.fake.calls if c[1] == "/v1/groups/all"]) == 1
    now[0] += 31  # after 30 s it is asked again, as for anyone not found
    await hb.client.get(f"/api/v1/collections/{other}/places")
    assert len([c for c in hb.fake.calls if c[1] == "/v1/groups/all"]) == 2


async def test_with_nothing_saved_a_failed_check_is_remembered_for_only_5_seconds(hb):
    now = _clock(hb)
    hb.fake.down = True
    hb.fake.calls.clear()
    assert (await hb.client.get("/api/v1/collections")).status_code == 503
    assert (await hb.client.get("/api/v1/collections")).status_code == 503
    assert len(hb.fake.calls) == 1  # not asked again at once
    now[0] += 6
    hb.fake.down = False
    assert (await hb.client.get("/api/v1/collections")).status_code == 200  # Retry works soon


async def test_with_only_expired_rows_a_failed_check_is_remembered_for_only_5_seconds(hb):
    now = _clock(hb)
    await hb.client.get("/api/v1/collections")
    await age_memberships(hb.app, STALE_S + 60)  # too old to fall back on
    hb.fake.down = True
    hb.fake.calls.clear()
    assert (await hb.client.get("/api/v1/collections")).status_code == 503
    assert len(hb.fake.calls) == 1
    now[0] += 6
    hb.fake.down = False
    assert (await hb.client.get("/api/v1/collections")).status_code == 200
