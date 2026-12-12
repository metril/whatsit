"""Gemini Interactions API."""

from whatsit.ai.providers import Base, b64, count, fit_long_side, pair, total, words
from whatsit.ai.types import AiError, AiImage, Prompt, Reply

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
REVISION = "2026-05-20"
IMAGE_TOKENS = 1120


class Gemini(Base):
    name = "gemini"
    box_style = "yx1000"
    credit_codes = frozenset({"quota_exceeded"})
    refusal_codes = frozenset(
        {
            "safety",
            "prohibited_content",
            "spii",
            "blocklist",
            "recitation",
            "content_blocked",
            "jailbreak",
        }
    )

    def fit(self, width: int, height: int) -> tuple[int, int]:
        return fit_long_side(width, height, 2048)

    def image_tokens(self, width: int, height: int) -> int:
        return IMAGE_TOKENS

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        parts: list[dict] = []
        for img in images:
            if img.label:
                parts.append({"type": "text", "text": img.label})
            parts.append(
                {"type": "image", "data": b64(img), "mime_type": "image/jpeg", "resolution": "high"}
            )
        parts.append({"type": "text", "text": prompt.user})
        body = {
            "model": self.model,
            "system_instruction": self.system(prompt),
            "input": parts,
            "response_format": {"type": "text", "mime_type": "application/json", "schema": schema},
            "generation_config": {"max_output_tokens": max_output, "thinking_level": "low"},
            "store": False,
        }
        headers = {"x-goog-api-key": self.secret, "Api-Revision": REVISION}
        return self.read(await self.fetch("POST", URL, headers=headers, body=body))

    def read(self, data: dict) -> Reply:
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else data
        tokens_in = count(usage.get("total_input_tokens"))
        # Thinking is billed as output, so it counts as output.
        tokens_out = total(usage.get("total_output_tokens"), usage.get("total_thought_tokens"))
        known = pair(tokens_in, tokens_out)
        if isinstance(data.get("error"), dict):
            raise AiError("refusal" if words(data) & self.refusal_codes else "invalid_response")
        if data.get("status") == "incomplete":
            raise AiError("truncated", tokens=known)
        steps = data.get("steps") if isinstance(data.get("steps"), list) else []
        text = "".join(
            part["text"]
            for step in steps
            if isinstance(step, dict) and step.get("type") == "model_output"
            for part in (step["content"] if isinstance(step.get("content"), list) else [])
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
        if not text:
            raise AiError("invalid_response", tokens=known)
        return Reply(text, tokens_in, tokens_out)
