"""Calls to Homebox for one person's key and one collection.

Hardening (no redirects, no proxies, no compression, size cap, nothing from a reply in a message)
lives in services.send; this adds Homebox's rules: bearer key, `X-Tenant`, and error kinds.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from whatsit.schemas import Collection, Place, normal_name, uuid_text
from whatsit.services import SendFailed, parse_json, send

log = logging.getLogger(__name__)

NAME = "Homebox"
MAX_DEPTH = 20  # Homebox itself stops about 10 levels down
MAX_NODES = 50_000
_NO_TENANT = ("/v1/groups/all", "/v1/users/self")
_WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})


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
    def __init__(self, message: str, *, maybe_done: bool = False) -> None:
        super().__init__(message)
        self.maybe_done = maybe_done


class PlaceExists(HomeboxError):
    def __init__(self, name: str) -> None:
        super().__init__(f"You already have a place called {name} there.")
        self.name = name


class NoPlaceType(HomeboxError):
    pass


class ParentNotFound(HomeboxError):
    pass


def _fields(body: Any) -> dict[str, str]:
    fields = body.get("fields") if isinstance(body, dict) else None
    if not isinstance(fields, dict):
        return {}
    return {str(k)[:100]: v[:300] for k, v in fields.items() if isinstance(v, str)}


def _rows(data: Any) -> list[Any]:
    """A list reply, bare or wrapped as {"items": [...]}."""
    if isinstance(data, dict):
        data = data.get("items")
    return data if isinstance(data, list) else []


def _tree(data: Any) -> list[Place]:
    """Places from a tree reply, built without recursion; unreadable nodes are dropped."""
    root: list[Place] = []
    stack: list[tuple[Any, list[Place], int]] = [(row, root, 1) for row in reversed(_rows(data))]
    count = 0
    while stack and count < MAX_NODES:
        node, into, depth = stack.pop()
        if not isinstance(node, dict) or not isinstance(node.get("name"), str):
            continue
        try:
            place_id = uuid_text(str(node.get("id")))
        except ValueError:
            continue
        count += 1
        place = Place(id=place_id, name=node["name"], children=[])
        into.append(place)
        children = node.get("children")
        if depth < MAX_DEPTH and isinstance(children, list):
            stack.extend((child, place.children, depth + 1) for child in reversed(children))
    _sort(root)
    return root


def _sort(places: list[Place]) -> None:
    stack = [places]
    while stack:
        level = stack.pop()
        level.sort(key=lambda p: (p.name.casefold(), p.id))
        stack.extend(p.children for p in level)


def find(tree: list[Place], place_id: str) -> Place | None:
    stack = list(tree)
    while stack:
        place = stack.pop()
        if place.id == place_id:
            return place
        stack.extend(place.children)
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
        params: dict[str, str] | None = None,
        json: Any = None,
        timeout: float = 10.0,
    ) -> Any:
        method = method.upper()
        write = method in _WRITES
        headers = {"Authorization": f"Bearer {self._token}"}
        if path not in _NO_TENANT:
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
                    timeout=timeout,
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
        if status >= 500 or 300 <= status < 400:
            raise HomeboxUnavailable(
                f"Homebox answered HTTP {status}.", maybe_done=write and status >= 500
            )
        data = None
        if body and status != 204:
            try:
                data = await asyncio.to_thread(parse_json, body)
            except ValueError:
                if status >= 400:
                    data = None
                else:
                    raise HomeboxUnavailable(
                        "The response did not look like it came from Homebox.", maybe_done=write
                    ) from None
        if status >= 400:
            raise HomeboxRejected(f"Homebox refused the request (HTTP {status}).", _fields(data))
        return data

    async def collections(self) -> list[Collection]:
        found = []
        for row in _rows(await self.request("GET", "/v1/groups/all")):
            if isinstance(row, dict) and isinstance(row.get("name"), str):
                try:
                    found.append(Collection(id=uuid_text(str(row.get("id"))), name=row["name"]))
                except ValueError:
                    continue
        return found

    async def places(self) -> list[Place]:
        return await asyncio.to_thread(_tree, await self.request("GET", "/v1/entities/tree"))

    async def create_place(self, name: str, parent_id: str | None) -> Place:
        """Create a place, unless one with that name is already there. Writes at most once."""
        types = _rows(await self.request("GET", "/v1/entity-types"))
        kind = next(
            (
                t["id"]
                for t in types
                if isinstance(t, dict)
                and t.get("isLocation") is True
                and isinstance(t.get("id"), str)
            ),
            None,
        )
        if kind is None:
            raise NoPlaceType("Homebox has no location type in this collection.")
        tree = await self.places()
        siblings = tree
        if parent_id is not None:
            parent = find(tree, parent_id)
            if parent is None:
                raise ParentNotFound("That place no longer exists.")
            siblings = parent.children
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
        parent = None if parent_id is None else find(tree, parent_id)
        for place in tree if parent_id is None else (parent.children if parent else []):
            if normal_name(place.name) == wanted:
                return place
        return None
