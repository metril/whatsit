"""Anthropic Messages API."""

import math

from whatsit.ai.providers import (
    Base,
    b64,
    count,
    fit_long_side,
    pair,
    remembered,
    total,
    version_of,
)
from whatsit.ai.types import AiError, AiImage, Prompt, Reply
from whatsit.services.ai import ANTHROPIC_VERSION

BASE = "https://api.anthropic.com/v1"
TILE = 28
# (longest side, tokens per picture): 4.7 and later, then earlier models
NEW_LIMITS, OLD_LIMITS = (2576, 4784), (1568, 1568)
_effort = remembered(dict)  # model -> whether it takes `effort`


def _tokens(width: int, height: int) -> int:
    return math.ceil(width / TILE) * math.ceil(height / TILE)


def _supports(caps: object, field: str) -> bool | None:
    """True or False when the model says; None when the reply says nothing."""
    item = caps.get(field) if isinstance(caps, dict) else None
    if isinstance(item, dict):
        item = item.get("supported")
    return item if isinstance(item, bool) else None


class Claude(Base):
    name = "anthropic"

    def limits(self) -> tuple[int, int]:
        version = version_of(self.model, r"claude-(?:[a-z]+-)?(\d+)(?:-(\d{1,2})(?!\d))?")
        return NEW_LIMITS if version and version >= (4, 7) else OLD_LIMITS

    def fit(self, width: int, height: int) -> tuple[int, int]:
        longest, budget = self.limits()
        w, h = fit_long_side(width, height, longest)
        # Smaller in steps of one tile along the long side until it fits the token budget.
        side = max(w, h)
        while _tokens(w, h) > budget and side > TILE:
            side -= TILE
            w, h = fit_long_side(width, height, side)
        return w, h

    def image_tokens(self, width: int, height: int) -> int:
        return _tokens(width, height)

    def headers(self) -> dict[str, str]:
        return {"x-api-key": self.secret, "anthropic-version": ANTHROPIC_VERSION}

    async def effort(self) -> bool:
        if self.model not in _effort:
            data = await self.fetch("GET", f"{BASE}/models/{self.model}", headers=self.headers())
            caps = data.get("capabilities")
            if (
                _supports(caps, "image_input") is False
                or _supports(caps, "structured_outputs") is False
            ):
                raise AiError("unsupported", sent=True)
            effort = caps.get("effort") if isinstance(caps, dict) else None
            low = _supports(effort, "low") is not False  # the level we ask for, if it says
            _effort[self.model] = _supports(caps, "effort") is True and low
        return _effort[self.model]

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
        if await self.effort():
            output_config["effort"] = "low"
        content: list[dict] = []
        for img in images:
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": b64(img)},
                    "transformations": {"oversized_image": "error"},
                }
            )
        content.append({"type": "text", "text": prompt.user})
        body = {
            "model": self.model,
            "max_tokens": max_output,
            "system": self.system(prompt),
            "messages": [{"role": "user", "content": content}],
            "output_config": output_config,
        }
        data = await self.fetch("POST", f"{BASE}/messages", headers=self.headers(), body=body)
        return self.read(data)

    def read(self, data: dict) -> Reply:
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens_in = total(
            usage.get("input_tokens"),
            usage.get("cache_creation_input_tokens"),
            usage.get("cache_read_input_tokens"),
        )
        tokens_out = count(usage.get("output_tokens"))
        known = pair(tokens_in, tokens_out)
        stop = data.get("stop_reason")
        if stop == "refusal":
            raise AiError("refusal", tokens=known)
        if stop in ("max_tokens", "model_context_window_exceeded"):
            raise AiError("truncated", tokens=known)
        blocks = data.get("content") if isinstance(data.get("content"), list) else []
        text = "".join(
            b["text"]
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
        if not text:
            raise AiError("invalid_response", tokens=known)
        return Reply(text, tokens_in, tokens_out)


Claude.credit_codes = frozenset({"enforced_spend_limit_reached"})
Claude.credit_prefix = "You have reached your specified"
