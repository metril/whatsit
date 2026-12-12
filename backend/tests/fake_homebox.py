"""A small Homebox for tests: keys map to collections, each with a tree of places and types."""

import asyncio
import itertools
import uuid

import httpx
import respx

HB = "https://homebox.example.com"
_ids = itertools.count(1)


def new_id() -> str:
    return str(uuid.UUID(int=next(_ids) + 10_000))


class FakeHomebox:
    def __init__(self, mock: respx.MockRouter) -> None:
        self.keys: dict[str, list[dict]] = {}  # key -> [{"id", "name"}]
        self.trees: dict[str, list[dict]] = {}  # collection id -> [{"id","name","children"}]
        self.types: dict[str, list[dict]] = {}  # collection id -> entity types
        self.calls: list[tuple[str, str, str, str | None]] = []  # method, path, key, tenant
        self.posts: list[dict] = []
        self.down = False
        self.no_default: set[str] = set()  # keys whose default collection is gone
        self.tenant_retry_down = False  # /groups/all with a tenant answers 503
        self.forced: httpx.Response | Exception | None = None  # answers everything
        self.post_waiting = asyncio.Event()  # set when a create is held at the gate
        self.post_gate: asyncio.Event | None = None  # creates wait here before being made
        self.override = None  # a function(request) that replaces the handler
        self.drop_create = False  # time out on a create without making the place
        self.lose_answer = False  # create the place, then time out
        mock.route(host="homebox.example.com").mock(side_effect=self._handle)

    def collection(self, key: str, name: str, *, tree=None, types=True) -> str:
        cid = new_id()
        self.keys.setdefault(key, []).append({"id": cid, "name": name})
        self.trees[cid] = tree if tree is not None else []
        self.types[cid] = (
            [
                {"id": new_id(), "name": "Item", "isLocation": False},
                {"id": new_id(), "name": "Room", "isLocation": True},
            ]  # fmt: skip
            if types
            else [{"id": new_id(), "name": "Item", "isLocation": False}]
        )
        return cid

    def place(self, name, children=()):
        return {"id": new_id(), "name": name, "type": "location", "children": list(children)}

    def find(self, cid, place_id):
        stack = list(self.trees[cid])
        while stack:
            node = stack.pop()
            if node["id"] == place_id:
                return node
            stack.extend(node["children"])
        return None

    def calls_with(self, key: str) -> list[tuple[str, str, str, str | None]]:
        return [c for c in self.calls if c[2] == key]

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.005)  # a network hop: other requests get to run meanwhile
        if self.override is not None:
            out = self.override(request)
            return await out if asyncio.iscoroutine(out) else out
        return await self._answer(request)

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        key = auth.removeprefix("Bearer ")
        path = request.url.path.removeprefix("/api")
        tenant = request.headers.get("x-tenant")
        self.calls.append((request.method, path, key, tenant))
        if path == "/v1/status" and self.forced is None and not self.down:
            return httpx.Response(200, json={"build": {"version": "0.27.1"}})
        if isinstance(self.forced, Exception):
            raise self.forced
        if self.forced is not None:
            return self.forced
        if self.down:
            return httpx.Response(503, text="<html>down</html>")
        if key not in self.keys:
            return httpx.Response(401, json={"error": "unauthorized"})
        mine = {g["id"] for g in self.keys[key]}
        if path == "/v1/users/self":
            if key in self.no_default:  # no default collection left: Homebox refuses even this
                return httpx.Response(403, json={"error": "forbidden"})
            return httpx.Response(200, json={"item": {"name": "name-of-" + key[:6]}})
        if path == "/v1/groups/all":
            # Like Homebox: the list is asked for inside a collection (the default one when no
            # tenant is sent), and a key with no usable collection there gets a 403.
            if tenant is None:
                if not mine or key in self.no_default:
                    return httpx.Response(403, json={"error": "forbidden"})
            elif tenant not in mine:
                return httpx.Response(403, json={"error": "forbidden"})
            elif self.tenant_retry_down:
                return httpx.Response(503, text="down")
            return httpx.Response(200, json=self.keys[key])
        if tenant not in mine:
            return httpx.Response(403, json={"error": "forbidden"})
        if path == "/v1/entities/tree":
            return httpx.Response(200, json=self.trees[tenant])
        if path == "/v1/entity-types":
            return httpx.Response(200, json=self.types[tenant])
        if path == "/v1/entities" and request.method == "POST":
            import json

            body = json.loads(request.content)
            if self.post_gate is not None:
                self.post_waiting.set()
                await self.post_gate.wait()
            self.posts.append(body)
            if self.drop_create:
                raise httpx.ReadTimeout("slow")
            node = self.place(body["name"])
            parent = self.find(tenant, body["parentId"]) if body.get("parentId") else None
            (parent["children"] if parent else self.trees[tenant]).append(node)
            if self.lose_answer:
                raise httpx.ReadTimeout("slow")
            return httpx.Response(201, json={"id": node["id"], "name": node["name"]})
        return httpx.Response(404, json={"error": "nope"})
