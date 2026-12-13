"""Calls to Paperless-ngx for one person's token.

Hardening (no redirects, no proxies, no compression, size cap, nothing from a reply in a message)
lives in services.send. Paperless's `next` link is never followed: it is built from the host
Paperless believes it has, so it could lead anywhere and would carry the token with it. Every
page is asked for by number against the configured address.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from whatsit.documents.schema import Named
from whatsit.services import MAX_LIST_BYTES, SendFailed, exchange, parse_json

NAME = "Paperless"
VERSION_HEADER = "application/json; version=10"
TIMEOUT_S = 15.0
PAGE_SIZE = 100
MAX_DOCS = 1000  # of one filter, per round; the oldest come first and the rest wait a round
MAX_THUMB = 2_000_000
THUMB_TYPES = frozenset({"image/webp", "image/png", "image/jpeg"})
REFUSED = "Paperless turned the token down. Reconnect it under Connections."
ODD = "The response did not look like it came from Paperless."
_LIST_FIELDS = "id,title,created,modified,correspondent"


class PaperlessError(Exception):
    """Unreachable, 5xx, not JSON. The text is ours; it never holds the token."""


class PaperlessRefused(PaperlessError):  # 401 or 403
    pass


@dataclass(frozen=True)
class PaperDoc:
    id: int
    title: str
    created: str | None
    modified: str
    correspondent: str | None
    content: str


def detail_link(paperless_url: str, doc_id: int) -> str:
    return f"{paperless_url.rstrip('/')}/documents/{doc_id}/details"


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


class Paperless:
    def __init__(self, url: str, token: str) -> None:
        self._base = f"{url.rstrip('/')}/api"
        self._token = token

    async def tags(self) -> list[Named]:
        return _named(await self._rows("/tags/", {}, MAX_DOCS))

    async def types(self) -> list[Named]:
        return _named(await self._rows("/document_types/", {}, MAX_DOCS))

    async def changed(self, since: str, tag_ids: list[int], type_ids: list[int]) -> list[PaperDoc]:
        """Every document with a chosen tag or type modified after `since`, oldest first."""
        asked = []
        if tag_ids:
            asked.append({"tags__id__in": ",".join(str(i) for i in tag_ids)})
        if type_ids:
            asked.append({"document_type__id__in": ",".join(str(i) for i in type_ids)})
        found: dict[int, dict] = {}
        for choice in asked:
            params = {
                **choice,
                "modified__gt": since,
                "ordering": "modified,id",
                "fields": _LIST_FIELDS,
            }
            for row in await self._rows("/documents/", params, MAX_DOCS):
                found.setdefault(_int(row.get("id")), row)
        rows = sorted(found.values(), key=lambda r: (_moment(_text(r, "modified")), r["id"]))
        names = await self._correspondents({r.get("correspondent") for r in rows})
        return [_doc(r, names, "") for r in rows]

    async def document(self, doc_id: int) -> PaperDoc:
        row = await self._get(f"/documents/{doc_id}/", {})
        if not isinstance(row, dict):
            raise PaperlessError(ODD)
        names = await self._correspondents({row.get("correspondent")})
        content = row.get("content")
        return _doc(row, names, content if isinstance(content, str) else "")

    async def thumb(self, doc_id: int) -> tuple[bytes, str]:
        _, headers, body = await self._call(f"/documents/{doc_id}/thumb/", {}, MAX_THUMB)
        kind = headers.get("content-type", "").split(";")[0].strip().lower()
        if kind not in THUMB_TYPES:
            raise PaperlessError(ODD)
        return body, kind

    async def _correspondents(self, ids: set[Any]) -> dict[int, str]:
        wanted = sorted(i for i in ids if isinstance(i, int) and not isinstance(i, bool))
        names: dict[int, str] = {}
        for start in range(0, len(wanted), PAGE_SIZE):
            chunk = ",".join(str(i) for i in wanted[start : start + PAGE_SIZE])
            for row in await self._rows("/correspondents/", {"id__in": chunk}, MAX_DOCS):
                if isinstance(row.get("id"), int) and isinstance(row.get("name"), str):
                    names[row["id"]] = row["name"]
        return names

    async def _rows(self, path: str, params: dict[str, str], cap: int) -> list[dict]:
        rows: list[dict] = []
        number = 1
        while len(rows) < cap:
            page = await self._get(
                path, {**params, "page": str(number), "page_size": str(PAGE_SIZE)}
            )
            results = page.get("results") if isinstance(page, dict) else None
            if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
                raise PaperlessError(ODD)
            rows += results
            if page.get("next") is None or not results:
                break
            number += 1
        return rows[:cap]

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        _, _, body = await self._call(path, params, MAX_LIST_BYTES)
        try:
            return await asyncio.to_thread(parse_json, body)
        except ValueError:
            raise PaperlessError(ODD) from None

    async def _call(
        self, path: str, params: dict[str, str], max_bytes: int
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            status, headers, body = await exchange(
                "GET",
                f"{self._base}{path}",
                name=NAME,
                credential="token",
                headers={
                    "Authorization": f"Token {self._token}",
                    "Accept": VERSION_HEADER,
                },
                params=params,
                timeout=TIMEOUT_S,
                max_bytes=max_bytes,
            )
        except SendFailed as exc:
            raise PaperlessError(str(exc)) from None
        if status in (401, 403):
            raise PaperlessRefused(REFUSED)
        if status >= 500:
            raise PaperlessError(f"Paperless had a server error (HTTP {status}).")
        if status >= 400:
            raise PaperlessError(f"Paperless refused the request (HTTP {status}).")
        if status >= 300:
            raise PaperlessError("Paperless redirected the request. Use the final address.")
        return status, headers, body


def _int(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise PaperlessError(ODD)


def _text(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        raise PaperlessError(ODD)
    return value


def _named(rows: list[dict]) -> list[Named]:
    return [
        Named(id=r["id"], name=r["name"])
        for r in rows
        if isinstance(r.get("id"), int) and isinstance(r.get("name"), str)
    ]


def _doc(row: dict, names: dict[int, str], content: str) -> PaperDoc:
    try:
        modified = _text(row, "modified")
        _moment(modified)
    except ValueError:
        raise PaperlessError(ODD) from None
    created = row.get("created")
    correspondent = row.get("correspondent")
    return PaperDoc(
        id=_int(row.get("id")),
        title=_text(row, "title"),
        created=created if isinstance(created, str) else None,
        modified=modified,
        correspondent=names.get(correspondent) if isinstance(correspondent, int) else None,
        content=content,
    )
