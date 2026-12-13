import httpx
import pytest
import respx
from fake_paperless import PL, WRONG_HOST, FakePaperless

from whatsit import paperless_client
from whatsit.paperless_client import Paperless, PaperlessError, PaperlessRefused

TOKEN = "pl-secret-token-1"


@pytest.fixture
def fake():
    with respx.mock(assert_all_called=False) as mock:
        f = FakePaperless(mock)
        f.user(TOKEN)
        yield f


def client(token=TOKEN):
    return Paperless(PL, token)


async def test_token_header_and_version(fake):
    fake.tag_names = {1: "receipt"}
    assert [t.model_dump() for t in await client().tags()] == [{"id": 1, "name": "receipt"}]
    request = fake.requests[0]
    assert request.headers["authorization"] == f"Token {TOKEN}"
    assert request.headers["accept"] == "application/json; version=10"
    assert request.url.host == "paperless.example.com"


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_is_401_and_403_only(fake, status):
    fake.forced = httpx.Response(status, json={"detail": "no"})
    with pytest.raises(PaperlessRefused):
        await client().document(1)
    with pytest.raises(PaperlessRefused):
        await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    for other in (400, 404, 429, 500, 503):
        fake.forced = httpx.Response(other, json={"detail": "x"})
        with pytest.raises(PaperlessError) as caught:
            await client().tags()
        assert not isinstance(caught.value, PaperlessRefused)


async def test_errors_never_hold_the_token(fake):
    failures = [
        httpx.Response(401, text=f"bad {TOKEN}"),
        httpx.Response(500, text=f"boom {TOKEN}"),
        httpx.Response(200, text=f"<html>{TOKEN}</html>"),
        httpx.Response(200, json={"results": "no"}),
        httpx.ConnectError(f"cannot reach {TOKEN}"),
        httpx.ReadTimeout(f"slow {TOKEN}"),
    ]
    for forced in failures:
        fake.forced = forced
        for call in (client().tags, client().types, lambda: client().document(1)):
            with pytest.raises(PaperlessError) as caught:
                await call()
            assert TOKEN not in str(caught.value)
            assert TOKEN not in repr(caught.value)
            assert caught.value.__cause__ is None


async def test_changed_is_union_of_tags_and_types(fake):
    fake.doc(1, "2026-03-01T10:00:00+00:00", tags=[5])
    fake.doc(2, "2026-03-01T09:00:00+00:00", document_type=7)
    fake.doc(3, "2026-03-01T11:00:00+00:00", tags=[5], document_type=7)  # in both: once
    fake.doc(4, "2026-03-01T12:00:00+00:00", tags=[9])  # neither
    fake.doc(5, "2026-02-01T12:00:00+00:00", tags=[5])  # before the cursor
    found = await client().changed("2026-02-15T00:00:00+00:00", [5], [7])
    assert [d.id for d in found] == [2, 1, 3]  # modified ascending
    assert all(d.content == "" for d in found)  # the list leaves content out
    asked = [r.url.params for r in fake.requests if r.url.path == "/api/documents/"]
    assert {p.get("tags__id__in") for p in asked} == {"5", None}
    assert {p.get("document_type__id__in") for p in asked} == {"7", None}
    assert all(p["modified__gt"] == "2026-02-15T00:00:00+00:00" for p in asked)
    assert all(p["ordering"] == "modified,id" for p in asked)
    assert await client().changed("2026-02-15T00:00:00+00:00", [], []) == []


async def test_changed_follows_pages_and_stops_at_limit(fake, monkeypatch):
    for i in range(1, 251):
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [d.id for d in found] == list(range(1, 251))
    reads = [r for r in fake.requests if r.url.params["page_size"] == "100"]
    assert [r.url.params["page"] for r in reads] == ["1", "2", "3"]
    check = fake.requests[-1].url.params  # one more question: how many are there in all
    assert check["page_size"] == "1" and "modified__lte" in check
    # Paperless's own `next` points somewhere else: it is never asked.
    assert all(r.url.host == "paperless.example.com" for r in fake.requests)
    assert WRONG_HOST not in str(fake.requests)
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    # Up to the cut point, whose tied neighbours were read too; nothing newer.
    assert [d.id for d in found] == list(range(1, 121))


async def test_capped_filter_holds_back_newer_documents_of_the_other(fake, monkeypatch):
    for i in range(1, 201):
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])
    fake.doc(500, "2026-03-02T00:00:00+00:00", document_type=7)
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [7])
    assert [d.id for d in found] == list(range(1, 121))  # not 500: the cursor would skip 121-200
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 1000)
    assert 500 in [d.id for d in await client().changed("2026-01-01T00:00:00+00:00", [5], [7])]


async def test_listing_403_is_no_names_but_401_is_refused(fake):
    fake.doc(1, "2026-03-01T10:00:00+00:00", tags=[5], correspondent=3)
    fake.correspondent_names = {3: "Example Shop"}
    fake.deny = {"/correspondents/": 403, "/tags/": 403, "/document_types/": 403}
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [(d.id, d.correspondent) for d in found] == [(1, None)]
    assert (await client().document(1)).correspondent is None
    assert await client().tags() == [] and await client().types() == []
    fake.deny = {"/tags/": 401}
    with pytest.raises(PaperlessRefused):
        await client().tags()


async def test_changed_compares_times_not_text(fake):
    fake.doc(1, "2026-03-01T10:00:00+02:00", tags=[5])  # 08:00 UTC
    fake.doc(2, "2026-03-01T09:00:00+00:00", tags=[5])
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [d.id for d in found] == [1, 2]


async def test_correspondent_named(fake):
    fake.correspondent_names = {3: "Example Shop", 4: "Other"}
    fake.doc(1, "2026-03-01T10:00:00+00:00", tags=[5], correspondent=3)
    fake.doc(2, "2026-03-01T11:00:00+00:00", tags=[5], correspondent=99)  # not visible
    fake.doc(3, "2026-03-01T12:00:00+00:00", tags=[5])
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [d.correspondent for d in found] == ["Example Shop", None, None]
    one = await client().document(1)
    assert (one.title, one.content, one.correspondent, one.created) == (
        "Document 1",
        "text of 1",
        "Example Shop",
        "2026-01-05",
    )


async def test_thumb_only_images_and_small(fake):
    fake.doc(1, "2026-03-01T10:00:00+00:00")
    body, kind = await client().thumb(1)
    assert kind == "image/webp" and body == fake.thumb_body
    fake.thumb_type = "text/html"
    with pytest.raises(PaperlessError):
        await client().thumb(1)
    fake.thumb_type = "image/png"
    fake.thumb_body = b"x" * 2_000_001
    with pytest.raises(PaperlessError):
        await client().thumb(1)


async def test_documents_tied_at_the_cap_all_come_back(fake, monkeypatch):
    for i in range(1, 201):
        fake.doc(i, "2026-03-01T10:00:00+00:00", tags=[5])
    fake.doc(300, "2026-03-02T00:00:00+00:00", tags=[5])
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [d.id for d in found] == list(range(1, 201))  # the tie is read to its end, no newer
    again = await client().changed("2026-03-01T10:00:00+00:00", [5], [])
    assert [d.id for d in again] == [300]


async def test_runaway_ties_raise_instead_of_skipping(fake, monkeypatch):
    for i in range(1, 401):
        fake.doc(i, "2026-03-01T10:00:00+00:00", tags=[5])
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    monkeypatch.setattr(paperless_client, "MAX_TIED", 250)
    with pytest.raises(PaperlessError, match="same moment"):
        await client().changed("2026-01-01T00:00:00+00:00", [5], [])


async def test_order_ignored_raises_instead_of_losing_rows(fake, monkeypatch):
    for i in range(250, 0, -1):  # newest first, as Paperless sorts when `ordering` is dropped
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])
    fake.ignore_ordering = True
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    with pytest.raises(PaperlessError):
        await client().changed("2026-01-01T00:00:00+00:00", [5], [])


async def test_repeated_tied_row_raises(fake, monkeypatch):
    for i in range(1, 251):
        fake.doc(i, "2026-03-01T10:00:00+00:00", tags=[5])
    fake.repeat_tie = True
    monkeypatch.setattr(paperless_client, "MAX_DOCS", 120)
    with pytest.raises(PaperlessError):
        await client().changed("2026-01-01T00:00:00+00:00", [5], [])


async def test_edit_during_a_read_restarts_it_and_loses_nothing(fake):
    for i in range(1, 251):
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])
    fake.after_first_page = lambda: fake.docs.pop(0)  # document 1 is deleted mid-read
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert [d.id for d in found] == list(range(2, 251))


async def test_edit_of_a_row_already_read_cannot_hide_another(fake):
    for i in range(1, 251):
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])

    def edit():  # document 1 was read; now it is edited and moves to the end, count unchanged
        fake.docs[0]["modified"] = "2026-03-02T00:00:00+00:00"

    fake.after_first_page = edit
    found = await client().changed("2026-01-01T00:00:00+00:00", [5], [])
    assert sorted(d.id for d in found) == list(range(1, 251))
    firsts = [
        r
        for r in fake.requests
        if r.url.params.get("page") == "1" and r.url.params["page_size"] == "100"
    ]
    assert len(firsts) >= 2  # the first read was thrown away


async def test_a_read_that_keeps_changing_gives_up(fake):
    for i in range(1, 251):
        fake.doc(i, f"2026-03-01T10:{i // 60:02d}:{i % 60:02d}+00:00", tags=[5])
    original = fake._page

    def always_shifting(request, rows):
        if request.url.params.get("page") == "2" and fake.docs:
            fake.docs.pop(0)
        return original(request, rows)

    fake._page = always_shifting
    with pytest.raises(PaperlessError):
        await client().changed("2026-01-01T00:00:00+00:00", [5], [])
