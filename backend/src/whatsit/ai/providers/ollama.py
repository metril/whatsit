"""Ollama, on its own address."""

from whatsit.ai.providers import Base, b64, count, fit_long_side, pair, remembered
from whatsit.ai.types import AiError, AiImage, Prompt, Reply

NUM_CTX = 16384
_thinks = remembered(dict)  # (address, model) -> whether it takes `think`


class Ollama(Base):
    name = "ollama"
    at_once = 1
    timeout_s = 600.0
    box_style = "none"

    def fit(self, width: int, height: int) -> tuple[int, int]:
        return fit_long_side(width, height, 1536)

    def image_tokens(self, width: int, height: int) -> int:
        return 0  # runs on the person's own machine

    async def thinks(self) -> bool:
        if self.model.lower().endswith("cloud"):
            # A cloud model takes no schema, and is not the local model people expect.
            raise AiError("unsupported", sent=False)
        key = (self.url, self.model)
        if key not in _thinks:
            data = await self.fetch(
                "POST", f"{self.url}/api/show", headers={}, body={"model": self.model}
            )
            caps = data.get("capabilities") if isinstance(data.get("capabilities"), list) else []
            if "vision" not in caps:
                raise AiError("unsupported")
            _thinks[key] = "thinking" in caps
        return _thinks[key]

    async def run(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply:
        thinks = await self.thinks()
        body: dict = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": self.system(prompt)},
                *({"role": "user", "content": i.label, "images": [b64(i)]} for i in images),
                {"role": "user", "content": prompt.user},
            ],
            "format": schema,
            "options": {"num_predict": max_output, "num_ctx": NUM_CTX},
        }
        if thinks:
            body["think"] = False
        data = await self.fetch("POST", f"{self.url}/api/chat", headers={}, body=body)
        known = pair(count(data.get("prompt_eval_count")), count(data.get("eval_count")))
        if data.get("done_reason") == "length":
            raise AiError("truncated", tokens=known)
        message = data.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text:
            raise AiError("invalid_response", tokens=known)
        return Reply(text, count(data.get("prompt_eval_count")), count(data.get("eval_count")))
