import gzip
import logging

import httpx
import pytest
import respx
from fake_homebox import HB, FakeHomebox

from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxForbidden,
    HomeboxRejected,
    HomeboxUnauthorized,
    HomeboxUnavailable,
    NoPlaceType,
    PlaceExists,
)

KEY = "key-secret-123"


@pytest.fixture
def fake():
    with respx.mock(assert_all_called=False) as mock:
        yield FakeHomebox(mock)


async def test_x_tenant_sent_on_every_collection_call(fake):
    cid = fake.collection(KEY, "Home", tree=[fake.place("Garage")])
    client = HomeboxClient(HB, KEY, cid)
    await client.places()
    await client.create_place("Shelf", None)
    await client.collections()
    scoped = [c for c in fake.calls if c[1] != "/v1/groups/all"]
    assert scoped and all(tenant == cid for *_, tenant in scoped)
    assert fake.calls[-1][1] == "/v1/groups/all" and fake.calls[-1][3] is None


async def test_a_collection_call_without_a_collection_is_refused(fake):
    with pytest.raises(ValueError):
        await HomeboxClient(HB, KEY).places()
    assert fake.calls == []


async def test_token_never_in_errors_or_logs(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.keys[KEY] = []
    cid = fake.collection(KEY, "Home")
    fake.down = True
    client = HomeboxClient(HB, KEY, cid)
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.places()
    assert KEY not in str(exc.value) and KEY not in repr(exc.value) and KEY not in repr(client)
    fake.down = False
    wrong = HomeboxClient(HB, "other-key", cid)
    with pytest.raises(HomeboxUnauthorized) as exc:
        await wrong.places()
    assert "other-key" not in str(exc.value) and "other-key" not in repr(wrong)
    assert KEY not in caplog.text and "other-key" not in caplog.text


async def test_redirect_not_followed(fake):
    cid = fake.collection(KEY, "Home")
    other = respx.mock(assert_all_called=False)
    with other:
        elsewhere = other.get("https://elsewhere.example.com/").mock(
            return_value=httpx.Response(200, json=[])
        )
        fake.forced = httpx.Response(302, headers={"location": "https://elsewhere.example.com/"})
        with pytest.raises(HomeboxUnavailable):
            await HomeboxClient(HB, KEY, cid).places()
        assert not elsewhere.called


async def test_html_reply_is_unavailable(fake):
    cid = fake.collection(KEY, "Home")
    fake.forced = httpx.Response(200, text="<html>sign in</html>")
    with pytest.raises(HomeboxUnavailable) as exc:
        await HomeboxClient(HB, KEY, cid).places()
    assert "sign in" not in str(exc.value)


async def test_compressed_and_huge_replies_are_unavailable(fake):
    cid = fake.collection(KEY, "Home")
    fake.forced = httpx.Response(
        200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"[]")
    )
    with pytest.raises(HomeboxUnavailable):
        await HomeboxClient(HB, KEY, cid).places()
    fake.forced = httpx.Response(200, content=b"[" + b" " * 5_100_000 + b"]")
    with pytest.raises(HomeboxUnavailable):
        await HomeboxClient(HB, KEY, cid).places()


async def test_timeout_on_post_sets_maybe_done(fake):
    cid = fake.collection(KEY, "Home")
    client = HomeboxClient(HB, KEY, cid)
    fake.forced = httpx.ReadTimeout("slow")
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.request("POST", "/v1/entities", json={"name": "x"})
    assert exc.value.maybe_done is True
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.request("GET", "/v1/entities/tree")
    assert exc.value.maybe_done is False
    fake.forced = httpx.ConnectError("no route")
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.request("POST", "/v1/entities", json={"name": "x"})
    assert exc.value.maybe_done is False  # nothing was sent
    fake.forced = httpx.Response(502)
    with pytest.raises(HomeboxUnavailable) as exc:
        await client.request("POST", "/v1/entities", json={"name": "x"})
    assert exc.value.maybe_done is True


async def test_error_kinds_and_422_fields(fake):
    cid = fake.collection(KEY, "Home")
    client = HomeboxClient(HB, KEY, cid)
    fake.forced = httpx.Response(422, json={"error": "bad", "fields": {"name": "too long"}})
    with pytest.raises(HomeboxRejected) as exc:
        await client.request("POST", "/v1/entities", json={})
    assert exc.value.fields == {"name": "too long"} and "too long" not in str(exc.value)
    fake.forced = httpx.Response(400, json={})
    with pytest.raises(HomeboxRejected):
        await client.request("POST", "/v1/entities", json={})
    fake.forced = None
    other = HomeboxClient(HB, KEY, "00000000-0000-0000-0000-000000000099")
    with pytest.raises(HomeboxForbidden):
        await other.places()


async def test_collection_id_must_be_a_uuid():
    with pytest.raises(ValueError):
        HomeboxClient(HB, KEY, "../../etc")


async def test_tree_is_sorted_and_tolerates_bad_nodes(fake):
    tree = [
        fake.place("b", [fake.place("z"), fake.place("A")]),
        fake.place("a"),
        {"id": "not-an-id", "name": "bad", "children": []},
        "junk",
    ]
    cid = fake.collection(KEY, "Home", tree=tree)
    places = await HomeboxClient(HB, KEY, cid).places()
    assert [p.name for p in places] == ["a", "b"]
    assert [p.name for p in places[1].children] == ["A", "z"]


async def test_create_place_uses_a_location_type(fake):
    cid = fake.collection(KEY, "Home")
    parent = fake.place("Garage")
    fake.trees[cid].append(parent)
    place = await HomeboxClient(HB, KEY, cid).create_place("Shelf B", parent["id"])
    room = next(t["id"] for t in fake.types[cid] if t["isLocation"])
    assert fake.posts == [{"name": "Shelf B", "entityTypeId": room, "parentId": parent["id"]}]
    assert place.name == "Shelf B" and fake.find(cid, place.id)


async def test_no_location_type(fake):
    cid = fake.collection(KEY, "Home", types=False)
    with pytest.raises(NoPlaceType):
        await HomeboxClient(HB, KEY, cid).create_place("Shelf", None)
    assert fake.posts == []


async def test_same_name_same_parent_is_refused(fake):
    cid = fake.collection(KEY, "Home", tree=[fake.place("Garage", [fake.place("Shelf  B")])])
    garage = fake.trees[cid][0]
    with pytest.raises(PlaceExists):
        await HomeboxClient(HB, KEY, cid).create_place("shelf b", garage["id"])
    await HomeboxClient(HB, KEY, cid).create_place("shelf b", None)  # another parent is fine
    assert len(fake.posts) == 1


async def test_lost_create_answer_returns_the_place_once(fake):
    cid = fake.collection(KEY, "Home")
    fake.lose_answer = True
    place = await HomeboxClient(HB, KEY, cid).create_place("Attic", None)
    assert place.name == "Attic" and fake.find(cid, place.id)
    assert len(fake.posts) == 1


async def test_lost_create_answer_that_did_not_create_is_unavailable(fake):
    cid = fake.collection(KEY, "Home")
    fake.drop_create = True
    with pytest.raises(HomeboxUnavailable) as exc:
        await HomeboxClient(HB, KEY, cid).create_place("Attic", None)
    assert exc.value.maybe_done is True and len(fake.posts) == 1
