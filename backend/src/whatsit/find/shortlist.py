"""Which Homebox items a photo might show. Code decides, never AI: the words the AI read or
described are searched, and only the best few items go on to be ranked. Reads only."""

from dataclasses import dataclass

from whatsit.documents.shortlist import MAX_TOKENS, MAX_WORD, MIN_WORD, opened, search_hits
from whatsit.homebox_client import HomeboxClient
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Place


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


def place_path(tree: list[Place], item: dict) -> list[str]:
    """Where an item is, from the place tree: place names top down, then the name of the item it
    sits in, if any. [] when the place can't be found. Lives here, not in the Homebox client,
    because cleaning names needs `recognise`, which saving must not reach."""
    parent = item.get("parent") if isinstance(item.get("parent"), dict) else {}
    location = item.get("location") if isinstance(item.get("location"), dict) else {}
    names: list[str] = []
    for ref in (location, parent):
        if isinstance(ref.get("id"), str) and (names := _names_to(tree, ref["id"])):
            break
    if not names:
        return []
    inside = parent.get("id")
    if isinstance(inside, str) and not _names_to(tree, inside) and parent.get("name"):
        names.append(clean_text(str(parent["name"]), 255))
    return names


def _names_to(tree: list[Place], place_id: str) -> list[str]:
    stack = [(p, [clean_text(p.name, 255)]) for p in reversed(tree)]
    while stack:
        place, path = stack.pop()
        if place.id == place_id:
            return path
        stack.extend((c, [*path, clean_text(c.name, 255)]) for c in reversed(place.children))
    return []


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
    tree = await client.places()
    return [
        Suspect(
            ref=f"s{n}",
            item_id=item_id,
            name=_text(row, "name"),
            manufacturer=_text(row, "manufacturer"),
            model_number=_text(row, "modelNumber"),
            description=_text(row, "description", 1000),
            place=place_path(tree, row),
        )
        for n, (item_id, row) in enumerate(found, 1)
        if not row.get("archived")
    ]
