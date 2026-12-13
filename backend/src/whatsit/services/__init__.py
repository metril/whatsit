"""Checks of outside services. Each returns a TestResult; none raises for a bad server."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from whatsit.schemas import TestResult

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0  # one deadline for a whole check, however many requests or pages it makes
MAX_BYTES = 1_000_000
MAX_LIST_BYTES = 5_000_000  # model lists: one hosted aggregator's is already 926 KB


class Checked(TestResult):
    """A TestResult that also carries the account the token belongs to."""

    account: str | None = None


class CheckFailed(Exception):
    """A problem to show the person; the text is ours, never from the server."""


def fail(message: str) -> Checked:
    return Checked(ok=False, message=message)


def lead(name: str) -> str:
    return name[:1].upper() + name[1:]


def wrong_server(name: str) -> CheckFailed:
    return CheckFailed(f"The response did not look like it came from {name}. Check the address.")


async def guarded(name: str, work: Callable[[], Awaitable[Checked]]) -> Checked:
    """Run a check under the one deadline; whatever goes wrong becomes a result."""
    try:
        async with asyncio.timeout(TIMEOUT_S):
            return await work()
    except CheckFailed as exc:
        return fail(str(exc))
    except TimeoutError:
        return fail(f"{lead(name)} timed out. Check the address and that it is running.")
    except Exception as exc:  # last resort: a hostile response must never become a 500
        log.warning("%s check failed unexpectedly: %s", name, type(exc).__name__)
        return fail(f"The response from {name} could not be understood.")


def _has_lone_surrogate(data: Any) -> bool:
    """Any string or key that cannot be encoded as UTF-8 (iterative: nesting can be deep)."""
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode()
            except UnicodeEncodeError:
                return True
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
    return False


_BAD = object()


def _parse(body: bytes) -> Any:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return _BAD
    # Text that cannot be encoded would fail later, when saved or sent back to the browser.
    return _BAD if _has_lone_surrogate(data) else data


def _key_rejected(body: bytes) -> bool:
    """Google answers an invalid API key with HTTP 400 and this reason, not 401."""
    try:
        details = json.loads(body)["error"]["details"]
        return any(isinstance(d, dict) and d.get("reason") == "API_KEY_INVALID" for d in details)
    except (ValueError, RecursionError, KeyError, TypeError):
        return False


class SendFailed(Exception):
    """The request did not produce a usable reply. The text is ours, never from the server.

    `sent` is False only when nothing can have reached the server (could not connect, bad
    address); a timeout or a dropped connection after that point leaves it True.
    """

    def __init__(self, message: str, *, sent: bool) -> None:
        super().__init__(message)
        self.sent = sent


def parse_json(body: bytes) -> Any:
    """The JSON in a reply; ValueError when it is not JSON or holds text that cannot be sent on."""
    data = _parse(body)
    if data is _BAD:
        raise ValueError("not usable JSON")
    return data


async def exchange(
    method: str,
    url: str,
    *,
    name: str,
    credential: str,
    headers: dict[str, str] | None = None,
    params: dict[str, str | list[str]] | None = None,
    json: Any = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    data: dict[str, str] | None = None,
    timeout: float = TIMEOUT_S,
    max_bytes: int = MAX_BYTES,
) -> tuple[int, dict[str, str], bytes]:
    """One request; (status, headers, body) or SendFailed. The one place that calls out.

    Redirects are not followed (a proxy sign-in page must not receive the credential), proxy
    variables are ignored (they could reroute it), compression is refused (so the size cap
    counts what is really sent), and nothing from the request or response goes into a message.
    """
    sent = {**(headers or {}), "Accept-Encoding": "identity"}
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            async with client.stream(
                method, url, headers=sent, params=params, json=json, files=files, data=data
            ) as resp:
                status = resp.status_code
                reply_headers = {k.lower(): v for k, v in resp.headers.items()}
                encoding = resp.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("identity", ""):
                    raise SendFailed(
                        f"{lead(name)} sent a compressed response, which is not accepted.",
                        sent=True,
                    )
                body = bytearray()
                async for chunk in resp.aiter_raw():
                    body += chunk
                    if len(body) > max_bytes:
                        raise SendFailed(
                            f"{lead(name)} sent a response that is too large.", sent=True
                        )
    except httpx.TimeoutException as exc:
        raise SendFailed(
            f"{lead(name)} timed out. Check the address and that it is running.",
            sent=not isinstance(exc, httpx.ConnectTimeout | httpx.PoolTimeout),
        ) from None
    except (httpx.InvalidURL, ValueError):  # a bad address, or a credential that is not ASCII
        raise SendFailed(
            f"Could not send a request to {name}. Check that the address is a valid web address "
            f"and that the {credential} has no unusual characters.",
            sent=False,
        ) from None
    except httpx.HTTPError as exc:
        log.debug("%s request failed: %s", name, type(exc).__name__)
        raise SendFailed(
            f"Could not reach {name}. Check the address.",
            sent=not isinstance(exc, httpx.ConnectError | httpx.PoolTimeout),
        ) from None
    log.debug("%s answered HTTP %d", name, status)
    return status, reply_headers, bytes(body)


async def send(
    method: str,
    url: str,
    *,
    name: str,
    credential: str,
    headers: dict[str, str] | None = None,
    params: dict[str, str | list[str]] | None = None,
    json: Any = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    data: dict[str, str] | None = None,
    timeout: float = TIMEOUT_S,
    max_bytes: int = MAX_BYTES,
) -> tuple[int, bytes]:
    """`exchange` without the reply's headers."""
    status, _, body = await exchange(
        method,
        url,
        name=name,
        credential=credential,
        headers=headers,
        params=params,
        json=json,
        files=files,
        data=data,
        timeout=timeout,
        max_bytes=max_bytes,
    )
    return status, body


async def get_json(
    url: str,
    *,
    name: str,
    credential: str,
    headers: dict[str, str] | None = None,
    params: dict[str, str | list[str]] | None = None,
    max_bytes: int = MAX_BYTES,
    forbidden: str | None = None,
) -> Any:
    """GET and parse JSON, or raise CheckFailed with advice. `forbidden` explains a 403."""
    try:
        status, body = await send(
            "GET",
            url,
            name=name,
            credential=credential,
            headers=headers,
            params=params,
            max_bytes=max_bytes,
        )
    except SendFailed as exc:
        raise CheckFailed(str(exc)) from None
    if 300 <= status < 400:
        raise CheckFailed(
            f"{lead(name)} redirected the request. Use the final address, without the redirect."
        )
    if status == 403 and forbidden:
        raise CheckFailed(forbidden)
    if status in (401, 403) or (status == 400 and _key_rejected(body)):
        raise CheckFailed(f"{lead(name)} rejected the {credential}. Check it and try again.")
    if status == 404:
        raise CheckFailed(
            f"{lead(name)} was not found at that address (HTTP 404). Check the address."
        )
    if status == 429:
        raise CheckFailed(f"{lead(name)} is limiting requests. Wait a moment and try again.")
    if status >= 500:
        raise CheckFailed(f"{lead(name)} had a server error (HTTP {status}). Try again later.")
    if status >= 400:
        raise CheckFailed(f"{lead(name)} refused the request (HTTP {status}).")
    # In a thread: a few MB of JSON takes tens of milliseconds, and the loop has other work.
    data = await asyncio.to_thread(_parse, body)
    if data is _BAD:
        raise wrong_server(name)
    return data
