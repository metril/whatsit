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
RESTARTS = 3  # a read that Paperless changes under us starts over this many times
MAX_TIED = 5000  # most documents sharing one change time that are read before giving up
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


class _Unsteady(PaperlessError):  # the list changed or came in the wrong order mid-read
    pass


class _NoPermission(PaperlessError):  # 403 on a list of names: the account may not view them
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
        return _named(await self._names("/tags/", {}))

    async def types(self) -> list[Named]:
        return _named(await self._names("/document_types/", {}))

    async def changed(self, since: str, tag_ids: list[int], type_ids: list[int]) -> list[PaperDoc]:
        """Every document with a chosen tag or type modified after `since`, oldest first."""
        asked = []
        if tag_ids:
            asked.append({"tags__id__in": ",".join(str(i) for i in tag_ids)})
        if type_ids:
            asked.append({"document_type__id__in": ",".join(str(i) for i in type_ids)})
        found: dict[int, dict] = {}
        cuts: list[datetime] = []  # where a filter stopped short of what Paperless has
        for choice in asked:
            params = {
                **choice,
                "modified__gt": since,
                "ordering": "modified,id",
                "fields": _LIST_FIELDS,
            }
            got, cut = await self._read("/documents/", params, MAX_DOCS, listing=False, ties=True)
            for row in got:
                found.setdefault(_int(row.get("id")), row)
            if cut:
                cuts.append(_moment(_text(got[-1], "modified")))
        rows = sorted(found.values(), key=lambda r: (_moment(_text(r, "modified")), r["id"]))
        if cuts:
            # Everything up to the oldest cut was read, ties included; past it, a filter may hold
            # documents not read yet, and the caller moves its cursor to the newest one returned.
            rows = [r for r in rows if _moment(_text(r, "modified")) <= min(cuts)]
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
            for row in await self._names("/correspondents/", {"id__in": chunk}):
                if isinstance(row.get("id"), int) and isinstance(row.get("name"), str):
                    names[row["id"]] = row["name"]
        return names

    async def _names(self, path: str, params: dict[str, str]) -> list[dict]:
        """Names of tags, types or correspondents. Without the permission to view them: none."""
        try:
            return (await self._read(path, params, MAX_DOCS, listing=True))[0]
        except _NoPermission:
            return []

    async def _read(
        self, path: str, params: dict[str, str], cap: int, *, listing: bool, ties: bool = False
    ) -> tuple[list[dict], bool]:
        """(rows, cut): every page by number, and whether the cap stopped it with more left.

        With `ties`, rows must come strictly in (modified, id) order, and the number of documents
        up to the newest one read must match what was read; otherwise the whole read starts over,
        and after `RESTARTS` tries it fails. Rows sharing the change time of the last row under
        the cap are read too: the next round asks for documents after that time, so none of them
        may be left behind."""
        for attempt in range(RESTARTS + 1):
            try:
                return await self._read_once(path, params, cap, listing=listing, ties=ties)
            except _Unsteady:
                if attempt == RESTARTS:
                    raise PaperlessError(
                        "Paperless kept changing while its documents were read. Try again."
                    ) from None
        raise AssertionError("unreachable")

    async def _read_once(
        self, path: str, params: dict[str, str], cap: int, *, listing: bool, ties: bool
    ) -> tuple[list[dict], bool]:
        rows: list[dict] = []
        number = 1
        more = False
        count = None
        while True:
            page = await self._get(
                path,
                {**params, "page": str(number), "page_size": str(PAGE_SIZE)},
                listing=listing,
            )
            results = page.get("results") if isinstance(page, dict) else None
            if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
                raise PaperlessError(ODD)
            if ties:
                # A deletion shifts later pages too, and can cancel out in the final tally.
                if count is None:
                    count = page.get("count")
                elif page.get("count") != count:
                    raise _Unsteady(ODD)
                after = _order(rows[-1]) if rows else None
                for row in results:
                    if after is not None and _order(row) <= after:
                        raise _Unsteady(ODD)
                    after = _order(row)
            rows += results
            more = page.get("next") is not None and bool(results)
            if not more:
                break
            if len(rows) >= cap and not ties:
                break
            if ties and len(rows) >= cap:
                if len(rows) > MAX_TIED:
                    raise PaperlessError(
                        "Too many Paperless documents changed at the same moment to read safely."
                    )
                if _moment(_text(rows[-1], "modified")) > _moment(_text(rows[cap - 1], "modified")):
                    break
            number += 1
        if ties and len(rows) > cap:
            pivot = _moment(_text(rows[cap - 1], "modified"))
            kept = [r for r in rows if _moment(_text(r, "modified")) <= pivot]
            await self._steady(path, params, kept, number, ties)
            return kept, more or len(kept) < len(rows)
        await self._steady(path, params, rows[:cap], number, ties)
        return rows[:cap], more or len(rows) > cap

    async def _steady(
        self, path: str, params: dict[str, str], read: list[dict], pages: int, ties: bool
    ) -> None:
        """An edited document moves to the end and shifts every later page by one, without
        changing a page's count or order. Ask how many documents there are up to the newest one
        read: if that is not the number of different documents read, something moved, and the
        read starts over."""
        if not ties or pages < 2 or not read:
            return
        ask = {
            k: v for k, v in params.items() if k not in ("ordering", "fields", "page", "page_size")
        }
        ask["modified__lte"] = _text(read[-1], "modified")
        ask["page"] = "1"
        ask["page_size"] = "1"
        page = await self._get(path, ask)
        if not isinstance(page, dict) or page.get("count") != len({r.get("id") for r in read}):
            raise _Unsteady(ODD)

    async def _get(self, path: str, params: dict[str, str], *, listing: bool = False) -> Any:
        _, _, body = await self._call(path, params, MAX_LIST_BYTES, listing=listing)
        try:
            return await asyncio.to_thread(parse_json, body)
        except ValueError:
            raise PaperlessError(ODD) from None

    async def _call(
        self, path: str, params: dict[str, str], max_bytes: int, *, listing: bool = False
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
        if status == 403 and listing:
            raise _NoPermission(ODD)
        if status in (401, 403):
            raise PaperlessRefused(REFUSED)
        if status >= 500:
            raise PaperlessError(f"Paperless had a server error (HTTP {status}).")
        if status >= 400:
            raise PaperlessError(f"Paperless refused the request (HTTP {status}).")
        if status >= 300:
            raise PaperlessError("Paperless redirected the request. Use the final address.")
        return status, headers, body


def _order(row: dict) -> tuple[datetime, int]:
    try:
        return _moment(_text(row, "modified")), _int(row.get("id"))
    except ValueError:
        raise PaperlessError(ODD) from None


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
