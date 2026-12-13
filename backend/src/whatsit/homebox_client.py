"""Calls to Homebox for one person's key and one collection.

Hardening (no redirects, no proxies, no compression, size cap, nothing from a reply in a message)
lives in services.send; this adds Homebox's rules: bearer key, `X-Tenant`, and error kinds.
"""

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

from whatsit.schemas import Collection, Place, Tag, normal_name, uuid_text
from whatsit.services import MAX_LIST_BYTES, SendFailed, parse_json, send

log = logging.getLogger(__name__)

NAME = "Homebox"
MAX_DEPTH = 20  # Homebox itself stops about 10 levels down
MAX_NODES = 50_000
MAX_PHOTO_BYTES = 30_000_000
TREE_LEVELS = 11  # Homebox's tree stops here, so nothing below can be seen
_NO_TENANT = ("/v1/groups/all", "/v1/users/self")
_WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def asset_of(item: dict) -> str | None:
    """The asset id Homebox gave an item; none when it has none yet (`""`, `000-000`)."""
    asset = item.get("assetId")
    return asset if isinstance(asset, str) and asset not in ("", "000-000") else None


class HomeboxError(Exception):
    """A problem to handle; the text is ours, never from Homebox."""


class HomeboxUnauthorized(HomeboxError):  # 401
    pass


class HomeboxForbidden(HomeboxError):  # 403
    pass


class HomeboxNotFound(HomeboxError):  # 404
    pass


class HomeboxRejected(HomeboxError):  # other 4xx
    def __init__(self, message: str, fields: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.fields = fields or {}


class HomeboxUnavailable(HomeboxError):  # 5xx, timeout, not JSON
    def __init__(
        self, message: str, *, maybe_done: bool = False, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.maybe_done = maybe_done
        self.status = status  # set when Homebox answered; None when it could not be reached


class UploadTooLarge(HomeboxError):  # 413
    pass


class PlaceExists(HomeboxError):
    def __init__(self, name: str) -> None:
        super().__init__(f"You already have a place called {name} there.")
        self.name = name


class NoPlaceType(HomeboxError):
    pass


class ParentNotFound(HomeboxError):
    pass


class TooDeep(HomeboxError):
    pass


_DROPPED = frozenset(
    {
        "createdAt",
        "updatedAt",
        "attachments",
        "children",
        "imageId",
        "thumbnailId",
        "location",
        "parent",
        "entityType",
        "tags",
    }
)


@dataclass(frozen=True)
class NewItem:
    name: str
    description: str
    quantity: int
    parent_id: str
    manufacturer: str
    model_number: str
    tag_ids: list[str]


def _id_of(value: Any) -> Any:
    return value.get("id") if isinstance(value, dict) else None


def is_place(row: dict) -> bool:
    kind = row.get("entityType")
    return (
        row.get("isLocation") is True
        or row.get("type") == "location"
        or (isinstance(kind, dict) and kind.get("isLocation") is True)
    )


def put_body(current: dict, changes: dict) -> dict:
    """What PUT must carry: everything the item has, in the shape PUT reads, then the changes."""
    body = {k: v for k, v in current.items() if k not in _DROPPED}
    if isinstance(current.get("parent"), dict):
        body["parentId"] = _id_of(current["parent"])
    if isinstance(current.get("entityType"), dict):
        body["entityTypeId"] = _id_of(current["entityType"])
    if isinstance(current.get("tags"), list):
        body["tagIds"] = [_id_of(t) for t in current["tags"] if _id_of(t)]
    if current.get("locationId") is None:
        body.pop("locationId", None)
    body.update(changes)
    return body


def _is_image(data: bytes) -> bool:
    head = data[:12]
    return (
        head.startswith((b"\xff\xd8", b"\x89PNG", b"GIF8"))
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
        or head[4:8] == b"ftyp"
    )


_UPLOAD_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _upload_lock() -> asyncio.Lock:
    """Homebox 0.27.1 answers 201 and keeps nothing for about half of the attachments that
    overlap, so this process sends them one at a time."""
    loop = asyncio.get_running_loop()
    lock = _UPLOAD_LOCKS.get(loop)
    if lock is None:
        lock = _UPLOAD_LOCKS[loop] = asyncio.Lock()
    return lock


def attachment_names(item: dict) -> set[str]:
    """Titles on the item. Homebox keeps the name after cleaning it (no `/`, `\\` or `..`), so
    compare only names that cleaning leaves alone."""
    rows = item.get("attachments")
    if not isinstance(rows, list):
        return set()
    return {r["title"] for r in rows if isinstance(r, dict) and isinstance(r.get("title"), str)}


def _fields(body: Any) -> dict[str, str]:
    fields = body.get("fields") if isinstance(body, dict) else None
    if not isinstance(fields, dict):
        return {}
    return {str(k)[:100]: v[:300] for k, v in fields.items() if isinstance(v, str)}


def _odd() -> HomeboxUnavailable:
    return HomeboxUnavailable("The response did not look like it came from Homebox.")


def _rows(data: Any) -> list[Any]:
    """A list reply. Anything else is not an answer: an empty list is the only way to say none."""
    if not isinstance(data, list):
        raise _odd()
    return data


def _tree(data: Any) -> list[Place]:
    """Places from a tree reply, built without recursion. One unreadable node spoils the reply:
    a partial tree would look like places that were removed."""
    root: list[Place] = []
    stack: list[tuple[Any, list[Place], int]] = [(row, root, 1) for row in reversed(_rows(data))]
    seen: set[str] = set()
    while stack:
        node, into, depth = stack.pop()
        if not isinstance(node, dict) or not isinstance(node.get("name"), str):
            raise _odd()
        try:
            place_id = uuid_text(str(node.get("id")))
        except ValueError:
            raise _odd() from None
        children = node.get("children")
        if children is not None and not isinstance(children, list):
            raise _odd()
        if place_id in seen:
            continue
        seen.add(place_id)
        if len(seen) > MAX_NODES:
            raise _odd()
        place = Place(id=place_id, name=node["name"], children=[])
        into.append(place)
        if depth < MAX_DEPTH and children:
            stack.extend((child, place.children, depth + 1) for child in reversed(children))
    _sort(root)
    return root


def _sort(places: list[Place]) -> None:
    stack = [places]
    while stack:
        level = stack.pop()
        level.sort(key=lambda p: (p.name.casefold(), p.id))
        stack.extend(p.children for p in level)


def find(tree: list[Place], place_id: str) -> tuple[Place, int] | None:
    """The place and its level (the top level is 1)."""
    stack = [(p, 1) for p in tree]
    while stack:
        place, level = stack.pop()
        if place.id == place_id:
            return place, level
        stack.extend((c, level + 1) for c in place.children)
    return None


class HomeboxClient:
    def __init__(
        self,
        url: str,
        token: str,
        collection_id: str | None = None,
        *,
        on_unauthorized: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._token = token
        self._collection_id = None if collection_id is None else str(UUID(collection_id))
        self._on_unauthorized = on_unauthorized

    def __repr__(self) -> str:  # the key must not reach a log through a traceback
        return f"HomeboxClient({self._collection_id})"

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | list[str]] | None = None,
        json: Any = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        data: dict[str, str] | None = None,
        timeout: float = 10.0,
        tenant: str | None = None,
        raw_up_to: int | None = None,
    ) -> Any:
        """`tenant` overrides the collection, for the one call that is made outside any.
        `raw_up_to` makes a good answer the bytes themselves (None when empty), up to that size."""
        method = method.upper()
        write = method in _WRITES
        headers = {"Authorization": f"Bearer {self._token}"}
        if tenant is not None:
            headers["X-Tenant"] = str(UUID(tenant))
        elif path not in _NO_TENANT:
            if self._collection_id is None:
                raise ValueError("this call needs a collection")
            headers["X-Tenant"] = self._collection_id
        try:
            async with asyncio.timeout(timeout):
                status, body = await send(
                    method,
                    f"{self._url}/api{path}",
                    name=NAME,
                    credential="key",
                    headers=headers,
                    params=params,
                    json=json,
                    files=files,
                    data=data,
                    timeout=timeout,
                    max_bytes=raw_up_to or MAX_LIST_BYTES,
                )
        except SendFailed as exc:
            raise HomeboxUnavailable(str(exc), maybe_done=write and exc.sent) from None
        except TimeoutError:
            raise HomeboxUnavailable("Homebox did not answer in time.", maybe_done=write) from None
        if status == 401:
            if self._on_unauthorized:
                await self._on_unauthorized()
            raise HomeboxUnauthorized("Homebox no longer accepts this key.")
        if status == 403:
            raise HomeboxForbidden("Homebox says you have no access to this collection.")
        if status == 404:
            raise HomeboxNotFound("Homebox could not find that.")
        if status == 413:
            raise UploadTooLarge("Homebox says that upload is too large.")
        if status >= 500 or 300 <= status < 400:
            raise HomeboxUnavailable(
                f"Homebox answered HTTP {status}.",
                maybe_done=write and status >= 500,
                status=status,
            )
        if raw_up_to is not None and status < 400:
            return body or None
        reply = None
        if body and status != 204:
            try:
                reply = await asyncio.to_thread(parse_json, body)
            except ValueError:
                if status >= 400:
                    reply = None
                else:
                    raise HomeboxUnavailable(
                        "The response did not look like it came from Homebox.", maybe_done=write
                    ) from None
        if status >= 400:
            raise HomeboxRejected(f"Homebox refused the request (HTTP {status}).", _fields(reply))
        return reply

    async def collections(self, via: str | None = None) -> list[Collection]:
        """What the key can reach. `via` asks from inside one collection (see Memberships)."""
        found: dict[str, Collection] = {}
        for row in _rows(await self.request("GET", "/v1/groups/all", tenant=via)):
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise _odd()
            try:
                found.setdefault(
                    (cid := uuid_text(str(row.get("id")))), Collection(id=cid, name=row["name"])
                )
            except ValueError:
                raise _odd() from None
        return list(found.values())

    async def tags(self) -> list[Tag]:
        """The collection's tags. One that is not readable spoils the reply."""
        found: dict[str, Tag] = {}
        for row in _rows(await self.request("GET", "/v1/tags")):
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise _odd()
            try:
                found.setdefault(
                    (tid := uuid_text(str(row.get("id")))), Tag(id=tid, name=row["name"])
                )
            except ValueError:
                raise _odd() from None
        return list(found.values())

    async def places(self) -> list[Place]:
        return await asyncio.to_thread(_tree, await self.request("GET", "/v1/entities/tree"))

    async def create_place(self, name: str, parent_id: str | None) -> Place:
        """Create a place, unless one with that name is already there. Writes at most once."""
        types = _rows(await self.request("GET", "/v1/entity-types"))
        for t in types:
            if not isinstance(t, dict) or not isinstance(t.get("isLocation"), bool):
                raise _odd()
            try:
                uuid_text(str(t.get("id")))
            except ValueError:
                raise _odd() from None
        kind = next(
            (
                t["id"]
                for t in types
                if t.get("isLocation") is True and isinstance(t.get("id"), str)
            ),
            None,
        )
        if kind is None:
            raise NoPlaceType("Homebox has no location type in this collection.")
        tree = await self.places()
        siblings = tree
        if parent_id is not None:
            hit = find(tree, parent_id)
            if hit is None:
                raise ParentNotFound("That place no longer exists.")
            if hit[1] >= TREE_LEVELS:
                raise TooDeep("Homebox does not show places this deep.")
            siblings = hit[0].children
        wanted = normal_name(name)
        for place in siblings:
            if normal_name(place.name) == wanted:
                raise PlaceExists(place.name)
        payload: dict[str, Any] = {"name": name, "entityTypeId": kind}
        if parent_id is not None:
            payload["parentId"] = parent_id
        try:
            made = await self.request("POST", "/v1/entities", json=payload)
        except HomeboxUnavailable as exc:
            if not exc.maybe_done:
                raise
            if found := await self._look_again(wanted, parent_id):
                return found
            raise
        made_id = made.get("id") if isinstance(made, dict) else None
        try:
            return Place(id=uuid_text(str(made_id)), name=name, children=[])
        except ValueError:
            # It was created, but the answer is unreadable: look instead of trying again.
            if found := await self._look_again(wanted, parent_id):
                return found
            raise HomeboxUnavailable(
                "The response did not look like it came from Homebox.", maybe_done=True
            ) from None

    async def _look_again(self, wanted: str, parent_id: str | None) -> Place | None:
        """The place a lost answer may have created, found by name under its parent."""
        try:
            tree = await self.places()
        except HomeboxError:
            return None
        hit = None if parent_id is None else find(tree, parent_id)
        for place in tree if parent_id is None else (hit[0].children if hit else []):
            if normal_name(place.name) == wanted:
                return place
        return None

    async def create_item(self, item: NewItem) -> str:
        """Create an item. A lost answer is maybe_done: the caller looks before trying again."""
        # No entityTypeId: Homebox then uses its own default item type.
        payload: dict[str, Any] = {
            "name": item.name,
            "description": item.description,
            "quantity": item.quantity,
            "parentId": item.parent_id,
            "manufacturer": item.manufacturer,
            "modelNumber": item.model_number,
            "tagIds": item.tag_ids,
        }
        made = await self.request("POST", "/v1/entities", json=payload)
        try:
            return uuid_text(str(_id_of(made)))
        except ValueError:
            raise HomeboxUnavailable(
                "The response did not look like it came from Homebox.", maybe_done=True
            ) from None

    async def item(self, item_id: str) -> dict:
        data = await self.request("GET", f"/v1/entities/{uuid_text(item_id)}")
        if not isinstance(data, dict):
            raise _odd()
        return data

    async def barcode(self, code: str) -> list[dict]:
        """What Homebox's product lookup knows about a barcode. 204 is "nothing", not trouble."""
        data = await self.request(
            "GET", "/v1/products/search-from-barcode", params={"productEAN": code}, timeout=5.0
        )
        if data is None:
            return []
        return [r for r in _rows(data) if isinstance(r, dict)]

    async def by_asset(self, asset_id: str) -> dict | None:
        """The item with an asset number (Homebox answers with a page of them), or None."""
        data = await self.request("GET", f"/v1/assets/{quote(asset_id, safe='')}")
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise _odd()
        first = next((r for r in rows if isinstance(r, dict)), None)
        return first

    async def update_item(self, item_id: str, current: dict, changes: dict) -> None:
        await self.request(
            "PUT", f"/v1/entities/{uuid_text(item_id)}", json=put_body(current, changes)
        )

    async def delete_item(self, item_id: str) -> None:
        await self.request("DELETE", f"/v1/entities/{uuid_text(item_id)}")

    async def newest_items(self, limit: int = 100) -> list[dict]:
        data = await self.request(
            "GET",
            "/v1/entities",
            params={
                "page": "1",
                "pageSize": str(limit),
                "orderBy": "createdAt",
                "orderDirection": "desc",
                "includeArchived": "true",
            },
        )
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise _odd()
        return rows

    async def search_items(self, q: str, limit: int = 10) -> list[dict]:
        """The best `limit` matches of a search. Places are left out. Rows may lack fields that
        `item` has (serial, model, maker)."""
        data = await self.request(
            "GET",
            "/v1/entities",
            params={"q": q, "page": "1", "pageSize": str(limit), "includeArchived": "true"},
        )
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise _odd()
        return [r for r in rows if not is_place(r)]

    async def items_in(
        self, place_ids: list[str] | None, q: str | None, *, page: int, size: int = 100
    ) -> tuple[list[dict], int]:
        """One page of items in the given places (all of them when None), narrowed by a search.
        Homebox matches the place an item is in, not the places below it, so the caller lists
        those too. Places are never rows; archived items are not asked for. (rows, total)."""
        params: dict[str, str | list[str]] = {"page": str(page), "pageSize": str(size)}
        if place_ids:
            params["parentIds"] = [uuid_text(p) for p in place_ids]  # one `parentIds=` each
        if q:
            params["q"] = q
        data = await self.request("GET", "/v1/entities", params=params)
        rows = data.get("items") if isinstance(data, dict) else None
        total = data.get("total") if isinstance(data, dict) else None
        if (
            not isinstance(rows, list)
            or not all(isinstance(r, dict) for r in rows)
            or not isinstance(total, int)
            or isinstance(total, bool)
        ):
            raise _odd()
        return [r for r in rows if not is_place(r)], total

    async def main_photo(self, item: dict) -> bytes | None:
        """The item's primary photo, as stored, or None when it has none (or the file is gone).
        `item` is a read of the whole item, which lists its attachments."""
        rows = item.get("attachments")
        photo = next(
            (
                r
                for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict)
                and r.get("type") == "photo"
                and r.get("primary") is True
                and r.get("mimeType") != "link/url"  # a link is not a file: Homebox redirects
                and isinstance(r.get("id"), str)
            ),
            None,
        )
        if photo is None or not isinstance(item.get("id"), str):
            return None
        try:
            data = await self.request(
                "GET",
                f"/v1/entities/{uuid_text(item['id'])}/attachments/{uuid_text(photo['id'])}",
                timeout=30.0,
                raw_up_to=MAX_PHOTO_BYTES,
            )
        except HomeboxNotFound:
            return None
        except HomeboxUnavailable as exc:
            if exc.status is None:  # a real failure to reach Homebox
                raise
            # 0.27.1 answers 500 for a missing attachment or file, and redirects links
            log.info("an item's photo could not be downloaded (HTTP %s)", exc.status)
            return None
        return data if data is not None and _is_image(data) else None

    async def create_tag(self, name: str) -> Tag:
        """Make a tag. A lost answer is maybe_done: the caller looks at the tags before again."""
        made = await self.request("POST", "/v1/tags", json={"name": name})
        try:
            return Tag(id=uuid_text(str(_id_of(made))), name=name)
        except ValueError:
            raise HomeboxUnavailable(
                "The response did not look like it came from Homebox.", maybe_done=True
            ) from None

    async def attach_photo(self, item_id: str, name: str, jpeg: bytes, *, primary: bool) -> None:
        async with _upload_lock():
            await self.request(
                "POST",
                f"/v1/entities/{uuid_text(item_id)}/attachments",
                files={"file": (name, jpeg, "image/jpeg")},
                data={"name": name, "type": "photo", "primary": "true" if primary else "false"},
                timeout=60.0,
            )

    async def attach_link(self, item_id: str, title: str, url: str, kind: str) -> None:
        """A link to a web page on the item (0.27.1 `/attachments/external`). `kind` is one of
        receipt, warranty, manual or attachment. A lost answer
        is maybe_done: read the item before trying again."""
        async with _upload_lock():
            await self.request(
                "POST",
                f"/v1/entities/{uuid_text(item_id)}/attachments/external",
                json={
                    "source_type": "link",
                    "external_id": url,
                    "title": title,
                    "attachment_type": kind,
                },
            )
