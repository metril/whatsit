"""OpenAI Responses API."""

import math
import re

from whatsit.ai.providers import (
    SCHEMA_NAME,
    Base,
    count,
    data_url,
    fit_long_side,
    pair,
    version_of,
)
from whatsit.ai.types import AiError, AiImage, Prompt, Reply

URL = "https://api.openai.com/v1/responses"
LONG_SIDE = 32
TILE = 32
# Documented ids only (a date suffix is ignored). Tokens per 32 px patch:
PER_PATCH = {
    "gpt-6-astra": 1.2,
    "gpt-5.6-sol": 1.2,
    "gpt-5.6-terra": 1.2,
    "gpt-5.6-luna": 1.2,
    "gpt-5.5": 1.2,
    "gpt-5.4": 1.2,
    "gpt-5.4-mini": 1.2,
    "gpt-5.4-nano": 1.2,
    "gpt-5.2": 1.2,
    "gpt-5-mini": 1.2,
    "gpt-5-nano": 1.5,
    "gpt-4.1-mini": 1.62,
    "gpt-4.1-nano": 2.46,
    "o4-mini": 1.72,
}
# (base, per 512 px tile) for the models that count tiles.
PER_TILE = {
    "gpt-5.1": (70, 140),
    "gpt-5": (70, 140),
    "gpt-4o": (85, 170),
    "gpt-4.1": (85, 170),
    "gpt-4o-mini": (2833, 5667),
    "o1": (75, 150),
    "o1-pro": (75, 150),
    "o3": (75, 150),
}
UNLISTED_PATCH = 2.5
WORST_TILE = (2833, 5667)  # the dearest documented; unknown models are reserved at least so
_DATED = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")
_MODEL = r"gpt-(\d+)(?:\.(\d+))?"


def tiles(width: int, height: int) -> int:
    """512 px tiles after OpenAI's resize: within 2048 square, then the short side to 768."""
    scale = min(1.0, 2048 / max(width, height))
    scale *= min(1.0, 768 / (min(width, height) * scale))
    return math.ceil(width * scale / 512) * math.ceil(height * scale / 512)


def reserve(model: str, width: int, height: int) -> int:
    """An upper bound: documented rates for documented models, the worst documented for others."""
    name = _DATED.sub("", model.lower())
    patches = math.ceil(width / TILE) * math.ceil(height / TILE)
    if name in PER_PATCH:
        return math.ceil(patches * PER_PATCH[name])
    if name in PER_TILE:
        base, each = PER_TILE[name]
        return base + each * tiles(width, height)
    base, each = WORST_TILE
    return max(math.ceil(patches * UNLISTED_PATCH), base + each * tiles(width, height))


class OpenAI(Base):
    name = "openai"
    credit_codes = frozenset(
        {
            "credit_balance_exhausted",
            "project_spend_limit_exceeded",
            "organization_spend_limit_exceeded",
            "insufficient_quota",
        }
    )

    def fit(self, width: int, height: int) -> tuple[int, int]:
        return fit_long_side(width, height, 2048)

    def image_tokens(self, width: int, height: int) -> int:
        return reserve(self.model, width, height)

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        version = version_of(self.model, _MODEL)
        detail = "original" if version and version >= (5, 4) else "high"
        content: list[dict] = []
        for img in images:
            if img.label:
                content.append({"type": "input_text", "text": img.label})
            content.append({"type": "input_image", "image_url": data_url(img), "detail": detail})
        content.append({"type": "input_text", "text": prompt.user})
        body: dict = {
            "model": self.model,
            "store": False,
            "instructions": self.system(prompt),
            "input": [{"role": "user", "content": content}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "schema": schema,
                }
            },
            "max_output_tokens": max_output,
        }
        if version and version[0] >= 5:
            body["reasoning"] = {"effort": "low"}
        headers = {"Authorization": f"Bearer {self.secret}"}
        return self.read(await self.fetch("POST", URL, headers=headers, body=body))

    def read(self, data: dict) -> Reply:
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens_in, tokens_out = count(usage.get("input_tokens")), count(usage.get("output_tokens"))
        known = pair(tokens_in, tokens_out)
        text, refused = [], False
        for item in data.get("output") if isinstance(data.get("output"), list) else []:
            parts = item.get("content") if isinstance(item, dict) else None
            for part in parts if isinstance(parts, list) else []:
                kind = part.get("type") if isinstance(part, dict) else None
                if kind == "refusal":
                    refused = True
                elif kind == "output_text" and isinstance(part.get("text"), str):
                    text.append(part["text"])
        details = data.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if refused or reason == "content_filter":
            raise AiError("refusal", tokens=known)
        if data.get("status") == "incomplete":
            raise AiError("truncated", tokens=known)
        if not text:
            raise AiError("invalid_response", tokens=known)
        return Reply("".join(text), tokens_in, tokens_out)
