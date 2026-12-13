"""A small Paperless-ngx 3.6 for tests: per-token users, filters, pages, a wrong `next` link."""

from datetime import datetime

import httpx
import respx

PL = "https://paperless.example.com"
WRONG_HOST = "http://elsewhere.example.net"
PNG = bytes.fromhex("89504e470d0a1a0a") + b"thumb"


def when(text: str) -> datetime:
    return datetime.fromisoformat(text)


class FakePaperless:
    def __init__(self, mock: respx.MockRouter) -> None:
        self.users: dict[str, str] = {}  # token -> account
        self.tag_names: dict[int, str] = {}
        self.type_names: dict[int, str] = {}
        self.correspondent_names: dict[int, str] = {}
        self.docs: list[dict] = []  # + "tags", "document_type", "content", "owner" (None = anyone)
        self.requests: list[httpx.Request] = []
        self.page_size_cap = 100
        self.forced: httpx.Response | Exception | None = None  # answers everything
        self.deny: dict[str, int] = {}  # path (after /api) -> status, for a missing permission
        self.ignore_ordering = False  # lists come in stored order, whatever was asked
        self.repeat_tie = False  # each later page starts with the last row of the page before
        self.after_first_page = None  # a function run once, after the first page of documents
        self.thumb_type = "image/webp"
        self.thumb_body = PNG
        mock.route(host="paperless.example.com").mock(side_effect=self._handle)

    def user(self, token: str, account: str = "alex") -> str:
        self.users[token] = account
        return token

    def doc(self, doc_id: int, modified: str, **fields) -> dict:
        doc = {
            "id": doc_id,
            "title": f"Document {doc_id}",
            "created": "2026-01-05",
            "modified": modified,
            "correspondent": None,
            "content": f"text of {doc_id}",
            "tags": [],
            "document_type": None,
            "owner": None,
            **fields,
        }
        self.docs.append(doc)
        return doc

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.forced is not None:
            if isinstance(self.forced, Exception):
                raise self.forced
            return self.forced
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Token ")
        account = self.users.get(token) if header.startswith("Token ") else None
        if account is None:
            return httpx.Response(401, json={"detail": "Invalid token."})
        path = request.url.path.removeprefix("/api")
        q = request.url.params
        if path in self.deny:
            return httpx.Response(self.deny[path], json={"detail": "no"})
        if path == "/ui_settings/":
            return httpx.Response(200, json={"user": {"username": account}})
        if path == "/tags/":
            return self._page(request, [{"id": i, "name": n} for i, n in self.tag_names.items()])
        if path == "/document_types/":
            return self._page(request, [{"id": i, "name": n} for i, n in self.type_names.items()])
        if path == "/correspondents/":
            wanted = {int(i) for i in q.get("id__in", "").split(",") if i}
            rows = [
                {"id": i, "name": n}
                for i, n in self.correspondent_names.items()
                if not wanted or i in wanted
            ]
            return self._page(request, rows)
        if path == "/documents/":
            answer = self._page(request, self._filtered(account, q))
            if self.after_first_page is not None and q.get("page", "1") == "1":
                edit, self.after_first_page = self.after_first_page, None
                edit()
            return answer
        parts = path.strip("/").split("/")
        if parts[0] == "documents" and len(parts) in (2, 3) and parts[1].isdigit():
            doc = next((d for d in self.visible(account) if d["id"] == int(parts[1])), None)
            if doc is None:
                return httpx.Response(404, json={"detail": "Not found."})
            if len(parts) == 3 and parts[2] == "thumb":
                return httpx.Response(
                    200, content=self.thumb_body, headers={"content-type": self.thumb_type}
                )
            return httpx.Response(200, json={k: v for k, v in doc.items() if k != "owner"})
        return httpx.Response(404, json={"detail": "Not found."})

    def visible(self, account: str) -> list[dict]:
        return [d for d in self.docs if d["owner"] in (None, account)]

    def _filtered(self, account: str, q) -> list[dict]:
        rows = self.visible(account)
        if "tags__id__in" in q:
            wanted = {int(i) for i in q["tags__id__in"].split(",")}
            rows = [d for d in rows if wanted & set(d["tags"])]
        if "document_type__id__in" in q:
            wanted = {int(i) for i in q["document_type__id__in"].split(",")}
            rows = [d for d in rows if d["document_type"] in wanted]
        if "modified__gt" in q:
            floor = when(q["modified__gt"])
            rows = [d for d in rows if when(d["modified"]) > floor]
        if "modified__lte" in q:
            ceiling = when(q["modified__lte"])
            rows = [d for d in rows if when(d["modified"]) <= ceiling]
        if q.get("ordering") == "modified,id" and not self.ignore_ordering:
            rows = sorted(rows, key=lambda d: (when(d["modified"]), d["id"]))
        fields = q.get("fields")
        if fields:
            keep = fields.split(",")
            rows = [{k: d[k] for k in keep if k in d} for d in rows]
        return rows

    def _page(self, request: httpx.Request, rows: list[dict]) -> httpx.Response:
        q = request.url.params
        size = min(int(q.get("page_size", 25)), self.page_size_cap)
        number = int(q.get("page", 1))
        chunk = rows[(number - 1) * size : number * size]
        if self.repeat_tie and number > 1:
            chunk = [rows[(number - 1) * size - 1], *chunk[:-1]]
        more = number * size < len(rows)
        # Paperless builds `next` from the host it believes it has: never to be followed.
        following = f"{WRONG_HOST}{request.url.path}?page={number + 1}" if more else None
        return httpx.Response(
            200, json={"count": len(rows), "next": following, "previous": None, "results": chunk}
        )
