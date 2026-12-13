"""The only Homebox access chat has: three bounded reads inside one person's collection.

What comes back is data for the AI to quote. An item's own words are never trusted: they are cut
and cleaned, and nothing in them chooses what is read next. The client belongs to one collection,
and no argument names another.
"""

from typing import Any

from whatsit.chat.schema import (
    FIELD_CHARS,
    MAX_PLACES,
    MAX_READS,
    MAX_ROWS,
    MAX_SENT_ROWS,
    PLACE_ROWS,
    SEARCH_MAX,
    SEARCH_MIN,
    Ledger,
    Read,
)
from whatsit.find.shortlist import place_path, place_paths
from whatsit.homebox_client import HomeboxClient, HomeboxNotFound
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Place, Tag

LIMIT = {"skipped": "limit reached"}


def _text(value: Any) -> str:
    return clean_text(value, FIELD_CHARS) if isinstance(value, str) else ""


def row_for_ai(item: dict, paths: dict[str, list[str]], tag_names: dict[str, str] | None) -> dict:
    """The least that answers "where is it": name, maker, model, quantity, tags, text and place.
    No id, serial, price, purchase details, custom fields or attachments. `tag_names` None means
    the person switched tags off for the AI: none are sent."""
    row: dict[str, Any] = {
        "name": _text(item.get("name")),
        "maker": _text(item.get("manufacturer")),
        "model": _text(item.get("modelNumber")),
        "quantity": item.get("quantity") if isinstance(item.get("quantity"), int) else 1,
        "description": _text(item.get("description")),
        "notes": _text(item.get("notes")),
        "place": place_path(paths, item),
    }
    if tag_names is not None:
        tags = item.get("tags") if isinstance(item.get("tags"), list) else []
        names = (
            tag_names.get(t["id"]) or t.get("name")
            for t in tags
            if isinstance(t, dict) and "id" in t
        )
        row["tags"] = [_text(n) for n in names if n]
    return row


def _inside(place: Place) -> list[str]:
    out, stack = [], [place]
    while stack and len(out) < PLACE_ROWS:
        node = stack.pop(0)
        out.append(node.id)
        stack.extend(node.children)
    return out


class Reads:
    def __init__(self, client: HomeboxClient, tree: list[Place], tags: list[Tag] | None) -> None:
        self._client = client
        self._tree = tree
        self._paths = place_paths(tree)
        self._tags = tags
        self._names = None if tags is None else {t.id: t.name for t in tags}

    # what is sent on every call: the places and tags, as refs
    def place_list(self, ledger: Ledger) -> list[dict]:
        """Up to 200 places as p1..., each with its path from the top. Fills the ledger."""
        out: list[dict] = []
        stack: list[tuple[Place, list[str]]] = [
            (p, [clean_text(p.name, 255)]) for p in reversed(self._tree)
        ]
        while stack and len(out) < MAX_PLACES:
            place, path = stack.pop()
            ref = next((r for r, p in ledger.places.items() if p.id == place.id), None)
            if ref is None:
                ref = f"p{len(ledger.places) + 1}"
                ledger.places[ref] = place
            out.append({"ref": ref, "path": path})
            stack.extend((c, [*path, clean_text(c.name, 255)]) for c in reversed(place.children))
        return out

    def tag_list(self, ledger: Ledger) -> list[dict] | None:
        if self._tags is None:
            return None
        for i, tag in enumerate(self._tags, 1):
            ledger.tags.setdefault(f"t{i}", tag)
        return [{"ref": r, "name": _text(t.name)} for r, t in ledger.tags.items()]

    # reads
    async def seed(self, ledger: Ledger, text: str) -> list[dict]:
        """The first look, before the AI is asked: free once per message. A second one counts
        like any read. Raw rows without archived items; `offer` makes refs."""
        if ledger.seeded:
            if ledger.used >= MAX_READS:
                return []
            ledger.used += 1
        ledger.seeded = True
        return self._live(await self._client.search_items(text[:SEARCH_MAX], MAX_ROWS))

    @staticmethod
    def _live(rows: list[dict]) -> list[dict]:
        return [r for r in rows if not r.get("archived")]

    def offer(self, ledger: Ledger, rows: list[dict]) -> list[dict]:
        """Give each row a ref (the same item keeps its ref) and the row the AI may see. A row
        already shown comes back as its ref alone; past 60 rows, new ones are left out."""
        out = []
        for row in rows:
            item_id = row.get("id")
            if not isinstance(item_id, str):
                continue
            ref = next((r for r, i in ledger.items.items() if i.get("id") == item_id), None)
            if ref is None:
                if len(ledger.items) >= MAX_SENT_ROWS:
                    continue
                ref = f"i{len(ledger.items) + 1}"
            ledger.items[ref] = row
            if ref in ledger.shown:
                out.append({"ref": ref, "shown": True})
            else:
                ledger.shown.add(ref)
                out.append({"ref": ref, **row_for_ai(row, self._paths, self._names)})
        return out

    async def run(self, ledger: Ledger, read: Read) -> dict:
        if ledger.used >= MAX_READS:
            return dict(LIMIT)
        ledger.used += 1  # refused reads count too: a loop of bad asks ends
        if read.tool != "item" and len(ledger.items) >= MAX_SENT_ROWS:
            return {"skipped": "enough read"}
        if read.tool == "search":
            q = " ".join(read.arg.split())
            if not SEARCH_MIN <= len(q) <= SEARCH_MAX:
                return {"refused": "search text must be 2 to 60 characters"}
            return {
                "items": self.offer(
                    ledger, self._live(await self._client.search_items(q, MAX_ROWS))
                )
            }
        if read.tool == "place":
            place = ledger.places.get(read.arg)
            if place is None:
                return {"refused": "unknown place ref"}
            rows, total = await self._client.items_in(_inside(place), None, page=1, size=PLACE_ROWS)
            return {"total": total, "items": self.offer(ledger, self._live(rows))}
        old = ledger.items.get(read.arg)
        if old is None:
            return {"refused": "unknown item ref"}
        try:
            fresh = await self._client.item(old["id"])
        except HomeboxNotFound:
            return {"gone": "no longer in Homebox"}
        if fresh.get("archived"):
            return {"gone": "no longer in Homebox"}
        ledger.items[read.arg] = {**fresh, "id": old["id"]}
        ledger.shown.add(read.arg)
        return {"item": row_for_ai(ledger.items[read.arg], self._paths, self._names)}
