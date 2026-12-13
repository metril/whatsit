from datetime import UTC, datetime, timedelta

import pytest
import respx
from fake_homebox import HB, FakeHomebox, new_id

from whatsit.documents.shortlist import search_tokens, shortlist
from whatsit.homebox_client import HomeboxClient
from whatsit.paperless_client import PaperDoc

KEY = "key-secret-123"
DAY = datetime(2026, 6, 10, tzinfo=UTC)


def stamp(days: float) -> str:
    return (DAY + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def paper(title="Receipt", content="", created="2026-06-10") -> PaperDoc:
    return PaperDoc(1, title, created, "2026-06-11T10:00:00+00:00", None, content)


@pytest.fixture
def world():
    with respx.mock(assert_all_called=False) as mock:
        fake = FakeHomebox(mock)
        cid = fake.collection(KEY, "Home")
        yield fake, cid, HomeboxClient(HB, KEY, cid)


def add(fake, cid, name, days, **fields) -> str:
    item_id = new_id()
    fake.items.setdefault(cid, {})[item_id] = {
        "id": item_id,
        "name": name,
        "createdAt": stamp(days),
        "archived": False,
        "manufacturer": "",
        "modelNumber": "",
        "serialNumber": "",
        **fields,
    }
    return item_id


def test_tokens_prefer_digits_then_capitals():
    got = search_tokens("the invoice for Bosch drill", "model GSR120 and cordless screws a4 12v")
    assert got[:3] == ["GSR120", "12v", "Bosch"]  # digits first, then capitals
    assert "the" not in got and "and" not in got and "a4" not in got  # stopwords, under 3 chars
    assert got.index("drill") > got.index("Bosch")


def test_tokens_capped_deduplicated_and_cut_at_4000():
    content = " ".join(f"word{chr(97 + i)}x" for i in range(20))
    assert len(search_tokens("", content)) == 10
    assert search_tokens("Drill drill DRILL", "") == ["Drill"]
    far = "x " * 2000 + "Latecomer"
    assert search_tokens("", far) == []


async def test_shortlist_scores_hits_and_recent(world):
    fake, cid, client = world
    twice = add(fake, cid, "Bosch drill", -400, modelNumber="GSR120", serialNumber="S-1")
    once = add(fake, cid, "Bosch saw", -300)
    recent = add(fake, cid, "Garden hose", 5)  # within 60 days after the document: +1
    old_recent = add(fake, cid, "Spade", -3)  # newest 20 cut-off is 7 days before the date
    got = await shortlist(client, paper("Bosch drill invoice", "drill"))
    ids = [c.item_id for c in got]
    assert ids[0] == twice and set(ids) == {twice, once, recent, old_recent}
    assert ids.index(once) < ids.index(old_recent) or ids.index(recent) < ids.index(old_recent)
    assert [c.ref for c in got] == [f"i{n}" for n in range(1, len(got) + 1)]
    first = got[0]
    assert (first.name, first.model_number, first.serial) == ("Bosch drill", "GSR120", "S-1")


async def test_shortlist_ties_go_to_newest(world):
    fake, cid, client = world
    older = add(fake, cid, "Bosch one", -500)
    newer = add(fake, cid, "Bosch two", -450)
    got = await shortlist(client, paper("Bosch"))
    assert [c.item_id for c in got] == [newer, older]


async def test_shortlist_capped_at_30_no_places(world):
    fake, cid, client = world
    for brand in ("Bosch", "Makita", "Hilti", "Festool"):
        for n in range(10):
            add(fake, cid, f"{brand} part {n}", -100 - n)
    add(fake, cid, "Bosch Garage", -1, isLocation=True)
    got = await shortlist(client, paper("Bosch Makita Hilti Festool"))
    assert len(got) == 30
    assert all("Garage" not in c.name for c in got)
    assert len(await shortlist(client, paper("Bosch Makita"), limit=5)) == 5


async def test_created_soon_after_the_document_scores_one_more(world):
    fake, cid, client = world
    soon = add(fake, cid, "Alpha", 5)
    late = add(fake, cid, "Beta", 100)  # newer, but past the 60 days: no bonus
    got = await shortlist(client, paper("Zzzzz"))
    assert [c.item_id for c in got] == [soon, late]


async def test_items_older_than_7_days_before_the_document_are_not_added(world):
    fake, cid, client = world
    add(fake, cid, "Alpha", -30)
    kept = add(fake, cid, "Beta", -6)
    got = await shortlist(client, paper("Zzzzz"))
    assert [c.item_id for c in got] == [kept]


async def test_only_the_20_newest_recent_items_are_added(world):
    fake, cid, client = world
    for n in range(25):
        add(fake, cid, f"Part {n}", -5 + n * 0.01)
    assert len(await shortlist(client, paper("Zzzzz"))) == 20
