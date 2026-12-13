"""What the five services share: one deadline, one way to turn a bad answer into an AiError."""

import asyncio
import base64
import logging
import math
import re
from typing import Any

from whatsit import services
from whatsit.ai.types import AiError, AiImage, Prompt, Reply
from whatsit.compose import FENCE
from whatsit.services import SendFailed
from whatsit.services.ai import NAMES

log = logging.getLogger(__name__)

BOX_RULES = {
    "pixels": "[left, top, right, bottom] around the thing, in pixels of that photo. "
    "Its size is given before the photo.",
    "yx1000": "[ymin, xmin, ymax, xmax] around the thing, scaled 0 to 1000.",
    "none": "always [].",
}
SCHEMA_NAME = "result"
_memories: list[dict | set] = []


def remembered[T: (dict, set)](kind: type[T]) -> T:
    """Something a provider learns once per model or address. `forget()` empties them (tests)."""
    memory = kind()
    _memories.append(memory)
    return memory


def forget() -> None:
    for memory in _memories:
        memory.clear()


def fit_long_side(width: int, height: int, longest: int) -> tuple[int, int]:
    """Scaled to a long side of at most `longest`; never enlarged."""
    big = max(width, height)
    if big <= longest:
        return width, height
    scale = longest / big
    return max(1, round(width * scale)), max(1, round(height * scale))


def b64(image: AiImage) -> str:
    return base64.b64encode(image.jpeg).decode("ascii")


def data_url(image: AiImage) -> str:
    return f"data:image/jpeg;base64,{b64(image)}"


def count(value: object) -> int | None:
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if ok else None  # type: ignore[return-value]


def pair(tokens_in: object, tokens_out: object) -> tuple[int, int] | None:
    i, o = count(tokens_in), count(tokens_out)
    return None if i is None and o is None else (i or 0, o or 0)


def total(*values: object) -> int | None:
    """The sum of the counts that are present; None when none is."""
    found = [v for v in map(count, values) if v is not None]
    return sum(found) if found else None


def version_of(model: str, pattern: str) -> tuple[int, int] | None:
    m = re.match(pattern, model.lower())
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


_WORDS = ("code", "type", "status", "reason", "error_code")


def words(data: object) -> set[str]:
    """Machine-readable error labels in a reply (lower case); never the server's prose."""
    found: set[str] = set()
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return found
    layers = [err]
    details = err.get("details")
    layers += [details] if isinstance(details, dict) else []
    layers += [d for d in details if isinstance(d, dict)] if isinstance(details, list) else []
    for layer in layers:
        found |= {v.lower() for k, v in layer.items() if k in _WORDS and isinstance(v, str)}
    return found


def _message(data: object) -> str:
    err = data.get("error") if isinstance(data, dict) else None
    msg = err.get("message") if isinstance(err, dict) else None
    return msg if isinstance(msg, str) else ""


def _retry_after(headers: dict[str, str]) -> float | None:
    try:
        seconds = float(headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class Base:
    name: str
    at_once = 3
    timeout_s = 120.0
    box_style = "pixels"
    credit_codes: frozenset[str] = frozenset()
    refusal_codes: frozenset[str] = frozenset()
    credit_prefix: str | None = None  # a 400 whose message starts so is about money

    def __init__(self, model: str, secret: str | None = None, url: str | None = None) -> None:
        self.model = model
        self.secret = secret or ""
        self.url = (url or "").rstrip("/")

    def box_rule(self) -> str:
        return BOX_RULES[self.box_style]

    def system(self, prompt: Prompt) -> str:
        # Only the fixed part, after the last fence: an edited prompt's braces stay as written.
        head, fence, tail = prompt.system.rpartition(FENCE)
        if not fence:
            return prompt.system.replace("{box_rule}", self.box_rule())
        return head + fence + tail.replace("{box_rule}", self.box_rule())

    def fit(self, width: int, height: int) -> tuple[int, int]:
        raise NotImplementedError

    def image_tokens(self, width: int, height: int) -> int:
        raise NotImplementedError

    async def call(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        try:
            async with asyncio.timeout(self.timeout_s):
                return await self.run(prompt, images, schema, max_output)
        except TimeoutError:
            raise AiError("connection") from None

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        raise NotImplementedError

    def error(self, status: int, headers: dict[str, str], body: bytes) -> AiError:
        """The kind of failure an HTTP error status means, from the labels and not the prose."""
        try:
            data = services.parse_json(body)
        except ValueError:
            data = None
        w = words(data)
        if w & self.refusal_codes:
            return AiError("refusal")
        credit = status == 402 or (status == 429 and bool(w & self.credit_codes))
        if self.credit_prefix and status == 400:
            credit = credit or _message(data).startswith(self.credit_prefix)
        if credit:
            return AiError("credit")
        if status in (401, 403) or (status == 400 and "api_key_invalid" in w):
            return AiError("auth")
        if status == 404:
            return AiError("unsupported")
        if status == 429:
            return AiError("rate_limit", retry_after=_retry_after(headers))
        if status in (408, 409) or status >= 500 or status < 400:
            return AiError("connection")
        return AiError("rejected")

    async def fetch(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: Any = None,
    ) -> dict:
        """One request; the parsed JSON object of a success, or an AiError."""
        sent = None
        try:
            status, reply_headers, raw = await services.exchange(
                method,
                url,
                name=NAMES[self.name],
                credential="key",
                headers=headers,
                json=body,
                timeout=self.timeout_s,
            )
        except SendFailed as exc:
            sent = exc.sent
        if sent is not None:  # raised outside the handler: no exception is kept in its chain
            raise AiError("connection", sent=sent)
        if not 200 <= status < 300:
            err = self.error(status, reply_headers, raw)
            err.status = status
            raise err
        try:
            data = services.parse_json(raw)
        except ValueError:
            raise AiError("invalid_response") from None
        if not isinstance(data, dict):
            raise AiError("invalid_response")
        return data
