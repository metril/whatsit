"""Which Homebox items a photo might show. Code decides, never AI: the words the AI read or
described are searched, and only the best few items go on to be ranked. Reads only."""

from dataclasses import dataclass

from whatsit.documents.shortlist import MAX_TOKENS, MAX_WORD, MIN_WORD, opened, search_hits
from whatsit.homebox_client import HomeboxClient, HomeboxError
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Place

MAX_OUTER_READS = 20


@dataclass(frozen=True)
class Suspect:
    ref: str
    item_id: str
    name: str
    manufacturer: str
    model_number: str
    description: str
    place: list[str]


def find_tokens(name: str, maker: str, model: str, text: list[str], words: list[str]) -> list[str]:
    """Search terms: model, maker, read text, described words, then the name. Each is 3 to 40
    characters, repeats (ignoring case) are dropped, at most 10."""
    out: list[str] = []
    seen: set[str] = set()
    for term in (model, maker, *text, *words, name):
        term = " ".join(term.split())
        if MIN_WORD <= len(term) <= MAX_WORD and term.casefold() not in seen:
            seen.add(term.casefold())
            out.append(term)
    return out[:MAX_TOKENS]


def place_paths(tree: list[Place]) -> dict[str, list[str]]:
    """Place id to its names top down, from one walk of the tree."""
    out: dict[str, list[str]] = {}
    stack = [(p, [clean_text(p.name, 255)]) for p in reversed(tree)]
    while stack:
        place, path = stack.pop()
        out.setdefault(place.id, path)
        stack.extend((c, [*path, clean_text(c.name, 255)]) for c in reversed(place.children))
    return out


def _ref(row: dict, key: str) -> dict:
    ref = row.get(key)
    return ref if isinstance(ref, dict) else {}


def place_path(
    paths: dict[str, list[str]], item: dict, outer: dict[str, list[str]] | None = None
) -> list[str]:
    """Where an item is, from the place paths: place names top down, then the names of the items
    it sits in, if any (`outer` knows the ones read). [] when the place can't be found. Lives
    here, not in the Homebox client, because cleaning names needs `recognise`, which saving must
    not reach."""
    parent, location = _ref(item, "parent"), _ref(item, "location")
    names: list[str] = []
    for ref in (location, parent):
        if isinstance(ref.get("id"), str) and (names := list(paths.get(ref["id"], []))):
            break
    if not names:
        return []
    inside = parent.get("id")
    if isinstance(inside, str) and inside not in paths:
        if outer and inside in outer:
            return list(outer[inside])
        if parent.get("name"):
            names.append(clean_text(str(parent["name"]), 255))
    return names


async def outer_items(
    client: HomeboxClient, rows: list[dict], paths: dict[str, list[str]], depth: int = 5
) -> dict[str, list[str]]:
    """For each item an item sits in (not a place): its full path, place then item names, found
    by following `parent`. Stops at the first place, at `depth` items, or after 20 reads in all."""
    reads, seen = 0, {}
    out: dict[str, list[str]] = {}

    async def read(item_id: str) -> dict | None:
        nonlocal reads
        if item_id not in seen:
            if reads >= MAX_OUTER_READS:
                return None
            reads += 1
            try:
                seen[item_id] = await client.item(item_id)
            except HomeboxError:
                seen[item_id] = None
        return seen[item_id]

    for row in rows:
        parent = _ref(row, "parent")
        first = parent.get("id")
        if not isinstance(first, str) or first in paths or first in out:
            continue
        base = paths.get(_ref(row, "location").get("id"), [])
        chain = [clean_text(str(parent.get("name") or ""), 255)]
        cur: str = first
        for _ in range(depth - 1):
            got = await read(cur)
            up = _ref(got, "parent") if got else {}
            if not up:
                base = base or paths.get(_ref(got or {}, "location").get("id"), [])
                break
            if up.get("id") in paths:
                base = paths[up["id"]]
                break
            if not isinstance(up.get("id"), str):
                break
            chain.append(clean_text(str(up.get("name") or ""), 255))
            cur = up["id"]
        if base:
            out[first] = [*base, *reversed(chain)]
    return out


def _text(row: dict, key: str, limit: int = 255) -> str:
    return clean_text(str(row.get(key) or ""), limit)


async def suspects(client: HomeboxClient, tokens: list[str], limit: int = 20) -> list[Suspect]:
    """Up to `limit` items, most searches first, ties to the newest. Archived ones are left out,
    and so is one that has gone since the search."""
    if not tokens:
        return []
    rows, hits = await search_hits(client, tokens)
    live = [i for i, row in rows.items() if not row.get("archived")]
    best = sorted(live, key=lambda i: (hits[i], str(rows[i].get("createdAt") or "")), reverse=True)
    best = best[:limit]
    full = await opened(client, [rows[i] for i in best])
    found = [(i, row) for i, row in zip(best, full, strict=True) if row is not None]
    if not found:
        return []
    paths = place_paths(await client.places())
    outer = await outer_items(client, [row for _, row in found], paths)
    return [
        Suspect(
            ref=f"s{n}",
            item_id=item_id,
            name=_text(row, "name"),
            manufacturer=_text(row, "manufacturer"),
            model_number=_text(row, "modelNumber"),
            description=_text(row, "description", 1000),
            place=place_path(paths, row, outer),
        )
        for n, (item_id, row) in enumerate(found, 1)
        if not row.get("archived")
    ]
