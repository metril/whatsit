"""Checks of outside services. Each returns a TestResult; none raises for a bad server."""

import asyncio
import logging
from typing import Any

import httpx

from whatsit.schemas import TestResult

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
MAX_BYTES = 1_000_000


class Checked(TestResult):
    """A TestResult that also carries the account the token belongs to."""

    account: str | None = None


class CheckFailed(Exception):
    """A problem to show the person; the text is ours, never from the server."""


def fail(message: str) -> Checked:
    return Checked(ok=False, message=message)


async def get_json(
    url: str,
    *,
    name: str,
    credential: str,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
) -> Any:
    """GET and parse JSON, or raise CheckFailed with advice.

    Redirects are not followed (a proxy sign-in page must not receive the credential), the
    body is capped, and nothing from the request or response goes into a message or log.
    """
    try:
        async with asyncio.timeout(TIMEOUT_S):
            async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
                async with client.stream("GET", url, headers=headers, params=params) as resp:
                    status = resp.status_code
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            raise CheckFailed(f"{name} sent a response that is too large.")
    except (TimeoutError, httpx.TimeoutException):
        raise CheckFailed(f"{name} timed out. Check the address and that it is running.") from None
    except httpx.HTTPError as exc:
        log.debug("%s request failed: %s", name, type(exc).__name__)
        raise CheckFailed(f"Could not reach {name}. Check the address.") from None
    log.debug("%s answered HTTP %d", name, status)
    if 300 <= status < 400:
        raise CheckFailed(
            f"{name} redirected the request. Use the final address, without the redirect."
        )
    if status in (401, 403):
        raise CheckFailed(f"{name} rejected the {credential}. Check it and try again.")
    if status == 404:
        raise CheckFailed(f"{name} was not found at that address (HTTP 404). Check the address.")
    if status == 429:
        raise CheckFailed(f"{name} is limiting requests. Wait a moment and try again.")
    if status >= 500:
        raise CheckFailed(f"{name} had a server error (HTTP {status}). Try again later.")
    if status >= 400:
        raise CheckFailed(f"{name} refused the request (HTTP {status}).")
    try:
        return httpx.Response(status, content=bytes(body)).json()
    except ValueError:
        raise CheckFailed(
            f"That address is not a {name} server (it did not return JSON)."
        ) from None
