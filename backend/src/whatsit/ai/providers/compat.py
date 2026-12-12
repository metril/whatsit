"""Any server that speaks OpenAI's chat completions."""

import json

from whatsit.ai.providers import SCHEMA_NAME, Base, count, data_url, fit_long_side, pair, remembered
from whatsit.ai.providers.openai import reserve
from whatsit.ai.types import AiError, AiImage, Prompt, Reply

_plain_json = remembered(set)  # (address, model) pairs that refused a schema


class Compat(Base):
    name = "openai_compat"
    at_once = 1
    timeout_s = 600.0

    def fit(self, width: int, height: int) -> tuple[int, int]:
        return fit_long_side(width, height, 2048)

    def image_tokens(self, width: int, height: int) -> int:
        return reserve(self.model, width, height)

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        key = (self.url, self.model)
        headers = {"Authorization": f"Bearer {self.secret}"} if self.secret else {}
        url = f"{self.url}/chat/completions"
        if key not in _plain_json:
            try:
                data = await self.fetch(
                    "POST", url, headers=headers, body=self.body(prompt, images, schema, max_output)
                )
                return self.read(data)
            except AiError as exc:
                if exc.status not in (400, 422):
                    raise
        # Once only: ask for plain JSON and put the schema in the prompt.
        body = self.body(prompt, images, schema, max_output, plain=True)
        reply = self.read(await self.fetch("POST", url, headers=headers, body=body))
        _plain_json.add(key)
        return reply

    def body(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int, plain=False
    ) -> dict:
        system = self.system(prompt)
        if plain:
            system += (
                "\n\nAnswer with one JSON object that matches this JSON schema:\n"
                + json.dumps(schema)
            )
            response_format: dict = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": schema},
            }
        content: list[dict] = []
        for img in images:
            if img.label:
                content.append({"type": "text", "text": img.label})
            content.append({"type": "image_url", "image_url": {"url": data_url(img)}})
        content.append({"type": "text", "text": prompt.user})
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "response_format": response_format,
            "max_tokens": max_output,
        }

    def read(self, data: dict) -> Reply:
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens_in, tokens_out = (
            count(usage.get("prompt_tokens")),
            count(usage.get("completion_tokens")),
        )
        known = pair(tokens_in, tokens_out)
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            raise AiError("invalid_response", tokens=known)
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise AiError("refusal", tokens=known)
        if choice.get("finish_reason") == "length":
            raise AiError("truncated", tokens=known)
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                p["text"]
                for p in content
                if isinstance(p, dict)
                and p.get("type") == "text"
                and isinstance(p.get("text"), str)
            )
        if not isinstance(content, str) or not content:
            raise AiError("invalid_response", tokens=known)
        return Reply(content, tokens_in, tokens_out)
