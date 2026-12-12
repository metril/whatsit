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
    TooDeep,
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


async def test_tree_is_sorted(fake):
    tree = [fake.place("b", [fake.place("z"), fake.place("A")]), fake.place("a")]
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


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"error": "nope"},
        None,
        "ok",
        "",
        [1],
        [{"id": "not-an-id", "name": "x"}],
        [{"name": "x"}],
        {"items": []},
    ],
)
async def test_odd_replies_are_unavailable_not_empty(fake, reply):
    cid = fake.collection(KEY, "Home")
    client = HomeboxClient(HB, KEY, cid)
    fake.forced = (
        httpx.Response(200, json=reply) if reply != "" else httpx.Response(200, content=b"")
    )
    with pytest.raises(HomeboxUnavailable):
        await client.collections()
    with pytest.raises(HomeboxUnavailable):
        await client.places()
    with pytest.raises(HomeboxUnavailable):
        await client.create_place("x", None)
    assert fake.posts == []


async def test_an_unreadable_row_makes_the_whole_reply_unavailable(fake):
    cid = fake.collection(KEY, "Home", tree=[fake.place("Fine"), {"id": "bad", "name": "x"}])
    with pytest.raises(HomeboxUnavailable):
        await HomeboxClient(HB, KEY, cid).places()
    fake.trees[cid] = [fake.place("Fine", [{"id": fake.place("x")["id"], "name": 5}])]
    with pytest.raises(HomeboxUnavailable):
        await HomeboxClient(HB, KEY, cid).places()


async def test_a_real_empty_list_is_empty(fake):
    cid = fake.collection(KEY, "Home")
    client = HomeboxClient(HB, KEY, cid)
    assert await client.places() == []
    fake.keys[KEY] = []
    fake.forced = httpx.Response(200, json=[])
    assert await client.collections() == []


async def test_duplicate_ids_are_dropped(fake):
    cid = fake.collection(KEY, "Home")
    fake.keys[KEY].append(dict(fake.keys[KEY][0]))
    assert len(await HomeboxClient(HB, KEY, cid).collections()) == 1
    twin = fake.place("Twin")
    fake.trees[cid] = [twin, dict(twin)]
    assert len(await HomeboxClient(HB, KEY, cid).places()) == 1


async def test_a_2mb_tree_is_accepted_and_an_over_5mb_reply_refused(fake):
    big = [fake.place("n" * 60) for _ in range(16_000)]
    cid = fake.collection(KEY, "Home", tree=big)
    client = HomeboxClient(HB, KEY, cid)
    assert len(await client.places()) == 16_000
    fake.forced = httpx.Response(200, content=b"[" + b" " * 5_100_000 + b"]")
    with pytest.raises(HomeboxUnavailable):
        await client.places()


async def test_a_connect_timeout_is_not_sent(fake):
    cid = fake.collection(KEY, "Home")
    fake.forced = httpx.ConnectTimeout("no route")
    with pytest.raises(HomeboxUnavailable) as exc:
        await HomeboxClient(HB, KEY, cid).request("POST", "/v1/entities", json={})
    assert exc.value.maybe_done is False


async def test_lost_answer_under_a_parent_looks_under_that_parent(fake):
    parent = fake.place("Garage")
    other = fake.place("Kitchen", [fake.place("Attic")])  # same name, another parent
    cid = fake.collection(KEY, "Home", tree=[parent, other])
    fake.lose_answer = True
    place = await HomeboxClient(HB, KEY, cid).create_place("Attic", parent["id"])
    assert place.id == parent["children"][0]["id"] != other["children"][0]["id"]
    assert len(fake.posts) == 1


async def test_a_create_that_was_never_sent_does_not_look_again(fake):
    cid = fake.collection(KEY, "Home")
    reads = lambda: len([c for c in fake.calls if c[1] == "/v1/entities/tree"])  # noqa: E731
    fake.forced = None
    real = fake._answer

    async def refuse_post(request):
        if request.method == "POST":
            raise httpx.ConnectError("no route")
        return await real(request)

    fake.override = refuse_post
    with pytest.raises(HomeboxUnavailable) as exc:
        await HomeboxClient(HB, KEY, cid).create_place("Attic", None)
    assert exc.value.maybe_done is False and reads() == 1


async def test_creating_below_the_last_visible_level_is_refused(fake):
    node = fake.place("L11")
    for i in range(10, 0, -1):
        node = fake.place(f"L{i}", [node])
    cid = fake.collection(KEY, "Home", tree=[node])
    deepest = node
    for _ in range(10):
        deepest = deepest["children"][0]
    with pytest.raises(TooDeep):
        await HomeboxClient(HB, KEY, cid).create_place("x", deepest["id"])
    above = deepest
    above = node
    for _ in range(9):
        above = above["children"][0]
    await HomeboxClient(HB, KEY, cid).create_place("x", above["id"])
    assert len(fake.posts) == 1


async def test_tags_are_read_with_the_collection(fake):
    cid = fake.collection(KEY, "Home")
    ids = ["11111111-2222-3333-4444-555555555555", "66666666-2222-3333-4444-555555555555"]

    def answer(request):
        assert request.url.path == "/api/v1/tags" and request.headers["x-tenant"] == cid
        rows = [{"id": ids[0], "name": "Workshop"}, {"id": ids[1], "name": "Garage"},
                {"id": ids[0], "name": "Again"}]  # fmt: skip
        return httpx.Response(200, json=rows)

    fake.override = answer
    tags = await HomeboxClient(HB, KEY, cid).tags()
    assert [(t.id, t.name) for t in tags] == [(ids[0], "Workshop"), (ids[1], "Garage")]


async def test_unreadable_tags_are_not_an_answer(fake):
    cid = fake.collection(KEY, "Home")
    for body in ({"not": "a list"}, [{"id": "nope", "name": "x"}], [{"id": 1}], ["x"]):
        fake.override = lambda request, body=body: httpx.Response(200, json=body)
        with pytest.raises(HomeboxUnavailable):
            await HomeboxClient(HB, KEY, cid).tags()
