"""A small Homebox for tests: keys map to collections, each with a tree of places and types."""

import asyncio
import itertools
import json
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import respx

HB = "https://homebox.example.com"
OPENED_ONLY = ("serialNumber", "modelNumber", "manufacturer")
_ids = itertools.count(1)
_clock = itertools.count(1)


def _peek(counter) -> int:
    return int(repr(counter).removeprefix("count(").removesuffix(")"))


def new_id() -> str:
    return str(uuid.UUID(int=next(_ids) + 10_000))


class FakeHomebox:
    def __init__(self, mock: respx.MockRouter, state_file: Path | None = None) -> None:
        self.mock = mock  # so a test can add another fake service beside this one
        self.keys: dict[str, list[dict]] = {}  # key -> [{"id", "name"}]
        self.trees: dict[str, list[dict]] = {}  # collection id -> [{"id","name","children"}]
        self.types: dict[str, list[dict]] = {}  # collection id -> entity types
        self.requests: list[httpx.Request] = []
        self.calls: list[tuple[str, str, str, str | None]] = []  # method, path, key, tenant
        self.posts: list[dict] = []
        self.tag_posts: list[dict] = []
        self.down = False
        self.no_default: set[str] = set()  # keys whose default collection is gone
        self.tenant_retry_down = False  # /groups/all with a tenant answers 503
        self.forced: httpx.Response | Exception | None = None  # answers everything
        self.post_waiting = asyncio.Event()  # set when a create is held at the gate
        self.post_gate: asyncio.Event | None = None  # creates wait here before being made
        self.override = None  # a function(request) that replaces the handler
        self.drop_create = False  # time out on a create without making the place
        self.lose_answer = False  # do any write, then time out
        self.fail_after_write = False  # do any write, then answer 503
        self.drop_next_attachment = False  # answer the next attachment 201 but keep nothing
        self.drop_all_attachments = False  # ... and every one after it
        self.drop_next_link = False  # the same for the next link
        self.upload_limit: int | None = None  # attachments bigger than this get 413
        self.tags: dict[str, list[dict]] = {}  # collection id -> [{"id", "name"}]
        self.items: dict[str, dict[str, dict]] = {}  # collection id -> id -> item (GET shape)
        self.assets: dict[str, int] = {}  # collection id -> asset ids handed out
        self.puts: list[dict] = []
        self.reads = 0  # GETs of entities and tags, for tests that count Homebox reads
        self.products: dict[str, list[dict]] = {}  # barcode -> what the product lookup finds
        self.barcode_queries: list[str] = []
        self.list_queries: list[list[tuple[str, str]]] = []  # each list read, as sent
        self.barcode_down = False  # the product lookup answers 503
        self.uploads: list[dict] = []
        self.files: dict[str, bytes] = {}  # attachment id -> what a download answers with
        self.links: list[dict] = []  # bodies of POST .../attachments/external
        self.state_file = state_file  # when set, rewritten after every write (see load_state)
        self.after_write: Callable[[], Awaitable[None]] | None = None  # runs once a write is kept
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

    def _save(self) -> None:
        if self.state_file is None:
            return
        state = {
            "keys": self.keys, "trees": self.trees, "types": self.types, "items": self.items,
            "ids": _peek(_ids), "clock": _peek(_clock), "assets": self.assets,
        }  # fmt: skip
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, self.state_file)

    def load_state(self, path: Path) -> None:
        """What another process left in its state file, and where its counters had got to."""
        global _ids, _clock
        state = json.loads(path.read_text())
        self.keys, self.trees = state["keys"], state["trees"]
        self.types, self.items = state["types"], state["items"]
        self.assets = state.get("assets", {})
        _ids, _clock = itertools.count(state["ids"]), itertools.count(state["clock"])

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
        self.requests.append(request)
        self.calls.append((request.method, path, key, tenant))
        if request.method == "GET" and path.startswith(("/v1/entities", "/v1/tags")):
            self.reads += 1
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
        if path == "/v1/tags" and request.method == "POST":
            body = json.loads(request.content)
            self.tag_posts.append(body)
            made = {"id": new_id(), "name": body["name"]}
            self.tags.setdefault(tenant, []).append(made)
            return await self._after_write(httpx.Response(201, json=made))
        if path == "/v1/tags":
            return httpx.Response(200, json=self.tags.get(tenant, []))
        if path == "/v1/products/search-from-barcode":
            code = request.url.params.get("productEAN", "")
            self.barcode_queries.append(code)
            if self.barcode_down:
                return httpx.Response(503, text="down")
            found = self.products.get(code)
            return httpx.Response(200, json=found) if found else httpx.Response(204)
        if path.startswith("/v1/assets/"):  # like Homebox: a page of the items with that asset id
            asset = path.removeprefix("/v1/assets/")
            rows = [r for r in self.items.get(tenant, {}).values() if r.get("assetId") == asset]
            return httpx.Response(200, json={"items": rows, "total": len(rows), "page": 1})
        if path == "/v1/entities/tree":
            return httpx.Response(200, json=self.trees[tenant])
        if path == "/v1/entity-types":
            return httpx.Response(200, json=self.types[tenant])
        if path == "/v1/entities" and request.method == "GET":
            return self._list(tenant, request)
        if path.startswith("/v1/entities/") and path != "/v1/entities/tree":
            rest = path.removeprefix("/v1/entities/").split("/")
            item = self.items.get(tenant, {}).get(rest[0])
            if item is None and len(rest) == 1 and request.method == "GET":
                place = self.find(tenant, rest[0])  # a place is an entity too
                if place is not None:
                    body = {"id": place["id"], "name": place["name"]}
                    body["entityType"] = {"isLocation": True}
                    return httpx.Response(200, json=body)
            if item is None:
                return httpx.Response(404, json={"error": "nope"})
            if len(rest) == 1 and request.method == "GET":
                return httpx.Response(200, json=item)
            if len(rest) == 1 and request.method == "DELETE":
                del self.items[tenant][rest[0]]
                return await self._after_write(httpx.Response(204))
            if len(rest) == 1 and request.method == "PUT":
                sent = json.loads(request.content)
                self.puts.append(sent)
                parent = sent.get("parentId")
                if parent and not self.find(tenant, parent) and parent not in self.items[tenant]:
                    return httpx.Response(404, json={"error": "nope"})  # like assertEntityInGroup
                skip = {"id", "attachments", "createdAt", "locationId", "parentId", "tagIds"}
                item.update({k: v for k, v in sent.items() if k not in skip})
                if sent.get("parentId"):
                    item["parent"] = {"id": sent["parentId"]}
                if "locationId" in sent:
                    item["locationId"] = sent["locationId"]
                if "tagIds" in sent:
                    item["tags"] = [{"id": t, "name": t} for t in sent["tagIds"]]
                return await self._after_write(httpx.Response(200, json=item))
            if len(rest) == 3 and rest[1] == "attachments" and request.method == "GET":
                # like 0.27.1: GET /v1/entities/{id}/attachments/{attachment_id} is the file itself
                # like 0.27.1: a link answers with a redirect, and a missing attachment or file
                # answers 500 (never 404)
                found = next((a for a in item.get("attachments") or [] if a["id"] == rest[2]), None)
                if found is not None and found.get("mimeType") == "link/url":
                    return httpx.Response(302, headers={"location": found.get("path", "/")})
                if found is None or rest[2] not in self.files:
                    return httpx.Response(500, json={"error": "internal"})
                return httpx.Response(
                    200, content=self.files[rest[2]],
                    headers={"content-type": "application/octet-stream"},
                )  # fmt: skip
            if rest[1:] == ["attachments", "external"] and request.method == "POST":
                body = json.loads(request.content)
                self.links.append({"item": rest[0], **body})
                if self.drop_next_link:
                    self.drop_next_link = False
                    return await self._after_write(httpx.Response(201, json=item))
                item.setdefault("attachments", []).append({
                    "id": new_id(), "title": body["title"], "path": body["external_id"],
                    "mimeType": "link/url", "type": body["attachment_type"], "primary": False,
                })  # fmt: skip
                return await self._after_write(httpx.Response(201, json=item))
            if rest[1:] == ["attachments"] and request.method == "POST":
                return await self._attach(item, request)
        if path == "/v1/entities" and request.method == "POST":
            body = json.loads(request.content)
            if self.post_gate is not None:
                self.post_waiting.set()
                await self.post_gate.wait()
            self.posts.append(body)
            if self.drop_create:
                raise httpx.ReadTimeout("slow")
            kinds = {t["id"]: t["isLocation"] for t in self.types[tenant]}
            if kinds.get(body.get("entityTypeId"), False) is False:  # no type: the item type
                made = {
                    "id": new_id(),
                    "name": body["name"],
                    "description": body.get("description", ""),
                    "quantity": body.get("quantity", 1),
                    "manufacturer": body.get("manufacturer", ""),
                    "modelNumber": body.get("modelNumber", ""),
                    "tags": [{"id": t, "name": t} for t in body.get("tagIds", [])],
                    "parent": {"id": body.get("parentId")},
                    "attachments": [],
                    "archived": False,
                    "assetId": self._asset(tenant),
                    "createdAt": (
                        datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=next(_clock))
                    ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                self.items.setdefault(tenant, {})[made["id"]] = made
                return await self._after_write(httpx.Response(201, json={"id": made["id"]}))
            node = self.place(body["name"])
            parent = self.find(tenant, body["parentId"]) if body.get("parentId") else None
            (parent["children"] if parent else self.trees[tenant]).append(node)
            return await self._after_write(
                httpx.Response(201, json={"id": node["id"], "name": node["name"]})
            )
        return httpx.Response(404, json={"error": "nope"})

    def _asset(self, tenant: str) -> str:
        """Like Homebox: the next asset id of the collection, `000-001`, `000-002`, ..."""
        self.assets[tenant] = self.assets.get(tenant, 0) + 1
        return f"000-{self.assets[tenant]:03d}"

    async def _after_write(self, ok: httpx.Response) -> httpx.Response:
        self._save()
        if self.after_write is not None:
            await self.after_write()
        if self.lose_answer:
            raise httpx.ReadTimeout("slow")
        if self.fail_after_write:
            return httpx.Response(503, text="down")
        return ok

    def _list(self, tenant: str, request: httpx.Request) -> httpx.Response:
        q = request.url.params
        rows = list(self.items.get(tenant, {}).values())
        if q.get("includeArchived") != "true":
            rows = [r for r in rows if not r.get("archived")]
        rows.sort(key=lambda r: r["createdAt"], reverse=True)
        if (term := q.get("q")) is not None:
            fields = ("name", "serialNumber", "modelNumber", "manufacturer", "notes")
            rows = [r for r in rows if any(term.casefold() in str(r.get(f) or "").casefold()
                                           for f in fields)]  # fmt: skip
        # Like Homebox's list, rows do not carry these: `GET /v1/entities/{id}` has them.
        rows = [{k: v for k, v in r.items() if k not in OPENED_ONLY} for r in rows]
        if parents := q.get_list("parentIds"):  # like 0.27.1: the place an item is in, not below
            rows = [r for r in rows if (r.get("location") or r.get("parent") or {}).get("id")
                    in parents]  # fmt: skip
        self.list_queries.append(list(q.multi_items()))
        size = int(q.get("pageSize", "100"))
        start = (int(q.get("page", "1")) - 1) * size
        return httpx.Response(200, json={"items": rows[start : start + size], "total": len(rows)})

    async def _attach(self, item: dict, request: httpx.Request) -> httpx.Response:
        raw = request.content
        if self.upload_limit is not None and len(raw) > self.upload_limit:
            return httpx.Response(413, text="too large")
        fields = dict(re.findall(rb'name="(\w+)"\r\n\r\n([^\r]*)\r\n', raw))
        names = {k.decode(): v.decode() for k, v in fields.items()}
        self.uploads.append(
            {"content_type": request.headers.get("content-type", ""), "raw": raw, **names}
        )
        if self.drop_next_attachment or self.drop_all_attachments:  # like 0.27.1 under load
            self.drop_next_attachment = False
            return await self._after_write(httpx.Response(201, json=item))
        item["attachments"].append(
            {"id": new_id(), "title": names.get("name"), "primary": names.get("primary") == "true"}
        )
        return await self._after_write(httpx.Response(201, json=item))
