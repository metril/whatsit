"""Which Homebox items a document might cover. Code decides, never AI: the document's own words
are searched, and only the best few items go on to be matched. Reads only; no Homebox write."""

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from whatsit.homebox_client import HomeboxClient, HomeboxNotFound, is_place
from whatsit.paperless_client import PaperDoc
from whatsit.recognise.rules import clean_text

MAX_TOKENS = 10
MIN_WORD = 3
MAX_WORD = 40
CONTENT_CHARS = 4_000
SEARCH_LIMIT = 10
NEWEST = 20
LEAD_DAYS = 7
SOON_DAYS = 60
OPEN_AT_ONCE = 5

_WORD = re.compile(r"\w[\w-]*")
STOPWORDS = frozenset(
    """the and for with from that this was were are not you your our has have had but all any can
    will would may per pcs qty total subtotal amount tax vat date invoice receipt order page
    number thank thanks payment paid card cash change item items description price unit
    customer account reference ref www com http https""".split()
)


@dataclass(frozen=True)
class Candidate:
    ref: str
    item_id: str
    name: str
    manufacturer: str
    model_number: str
    serial: str


def search_tokens(title: str, content: str) -> list[str]:
    """Words of 3 or more characters from the title and the start of the text, stopwords out.
    Words with a digit come first, then capitalised ones, then the rest; at most 10."""
    seen: set[str] = set()
    digits: list[str] = []
    capitals: list[str] = []
    rest: list[str] = []
    for word in _WORD.findall(f"{title} {content[:CONTENT_CHARS]}"):
        word = word.strip("-_")
        key = word.casefold()
        if not MIN_WORD <= len(word) <= MAX_WORD or key in STOPWORDS or key in seen:
            continue
        seen.add(key)
        if any(ch.isdigit() for ch in word):
            digits.append(word)
        elif word[0].isupper():
            capitals.append(word)
        else:
            rest.append(word)
    return [*digits, *capitals, *rest][:MAX_TOKENS]


def _day(text: str | None) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def search_hits(
    client: HomeboxClient, tokens: list[str]
) -> tuple[dict[str, dict], dict[str, int]]:
    """Each token is one search. Rows by id, and how many searches found each; places skipped."""
    rows: dict[str, dict] = {}
    hits: dict[str, int] = {}
    for token in tokens:
        for row in await client.search_items(token, SEARCH_LIMIT):
            if isinstance(row.get("id"), str) and not is_place(row):
                rows.setdefault(row["id"], row)
                hits[row["id"]] = hits.get(row["id"], 0) + 1
    return rows, hits


async def shortlist(
    client: HomeboxClient, doc: PaperDoc, limit: int = 30, newest: list[dict] | None = None
) -> list[Candidate]:
    """Up to `limit` items, best first. An item scores one for each search that found it, plus one
    when it was created within 60 days after the document's date; ties go to the newest.
    `newest` is the collection's newest items when the caller already has them."""
    when = _day(doc.created) or _day(doc.modified) or datetime.now(UTC)
    rows, hits = await search_hits(client, search_tokens(doc.title, doc.content))
    since = when - timedelta(days=LEAD_DAYS)
    fresh = 0
    for row in newest if newest is not None else await client.newest_items(100):
        created = _day(row.get("createdAt"))
        if not isinstance(row.get("id"), str) or is_place(row) or created is None:
            continue
        if created >= since and fresh < NEWEST:
            fresh += 1
            rows.setdefault(row["id"], row)
            hits.setdefault(row["id"], 0)

    def rank(item_id: str) -> tuple[int, str]:
        created = _day(rows[item_id].get("createdAt"))
        soon = created is not None and when <= created <= when + timedelta(days=SOON_DAYS)
        return hits[item_id] + (1 if soon else 0), str(rows[item_id].get("createdAt") or "")

    best = sorted(rows, key=rank, reverse=True)[:limit]
    full = await opened(client, [rows[i] for i in best])
    found = [(i, row) for i, row in zip(best, full, strict=True) if row is not None]
    return [
        Candidate(
            ref=f"i{n}",
            item_id=item_id,
            name=_text(row, "name"),
            manufacturer=_text(row, "manufacturer"),
            model_number=_text(row, "modelNumber"),
            serial=_text(row, "serialNumber"),
        )
        for n, (item_id, row) in enumerate(found, 1)
    ]


async def opened(client: HomeboxClient, rows: list[dict]) -> list[dict | None]:
    """A list row has no serial, model or maker, so each finalist is opened. One that has gone
    since the search is dropped."""
    gate = asyncio.Semaphore(OPEN_AT_ONCE)

    async def one(row: dict) -> dict | None:
        async with gate:
            try:
                return {**row, **await client.item(row["id"])}
            except HomeboxNotFound:
                return None

    return list(await asyncio.gather(*(one(r) for r in rows)))


def _text(row: dict, key: str) -> str:
    return clean_text(str(row.get(key) or ""), 255)
