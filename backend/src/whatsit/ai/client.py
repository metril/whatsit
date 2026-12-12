"""The only way to call an AI service: limit, reserve, call, settle, validate."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from pydantic import BaseModel, ValidationError

from whatsit.ai import provider_for as choose
from whatsit.ai.types import AiError, AiImage, BoxStyle, Prompt, Provider, Reply
from whatsit.spending import Paused, Reservation, Spending

MAX_OUTPUT = 8000  # thinking included
MAX_OUTPUT_AFTER_CUT = 16000
EXTRA_INPUT = 1000  # headroom for what we cannot count


@dataclass(frozen=True)
class AiResult[T]:
    value: T
    model: str
    box_style: BoxStyle
    input_tokens: int
    output_tokens: int
    ms: int


def mistakes(exc: ValidationError) -> str:
    """Where and why, never what was in the answer."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}" for e in exc.errors()
    )


class Ai:
    def __init__(
        self,
        spending: Spending,
        settings,
        *,
        provider_for: Callable[..., Provider | None] = choose,
    ) -> None:
        self._spending = spending
        self._settings = settings
        self._provider_for = provider_for

    async def generate[T: BaseModel](
        self,
        task: str,
        images: list[AiImage],
        prompt: Prompt,
        schema: type[T],
        *,
        person_id: int | None,
        group_id: str | None,
    ) -> AiResult[T]:
        provider = self._provider_for(self._settings.get())
        if provider is None:
            raise Paused("ai_off")
        spec = schema.model_json_schema()
        asked = Ask(task, images, spec, person_id, group_id)
        tokens_in = tokens_out = ms = 0
        room, cut, fixed = MAX_OUTPUT, False, False
        current = prompt
        while True:
            try:
                got = await self._once(provider, asked, current, room)
            except AiError as exc:
                if exc.kind == "truncated" and not cut:
                    cut, room = True, MAX_OUTPUT_AFTER_CUT
                    continue
                if exc.kind != "invalid_response" or fixed:
                    raise
                note = "The answer could not be read as JSON."
                fixed, current = True, retry_prompt(prompt, note)
                continue
            reply, took = got
            tokens_in += reply.input_tokens or 0
            tokens_out += reply.output_tokens or 0
            ms += took
            try:
                value = schema.model_validate_json(reply.text)
            except ValidationError as exc:
                if fixed:
                    raise AiError("invalid_response") from None
                fixed, current = True, retry_prompt(prompt, mistakes(exc))
                continue
            return AiResult(value, provider.model, provider.box_style, tokens_in, tokens_out, ms)

    async def _once(
        self, provider: Provider, ask: "Ask", prompt: Prompt, room: int
    ) -> tuple[Reply, int]:
        """One provider call with its own reservation and its own usage row."""
        r = await self._spending.reserve(
            person_id=ask.person_id,
            group_id=ask.group_id,
            task=ask.task,
            provider=provider,
            input_bound=bound(provider, ask.images, prompt, ask.spec),
            max_output=room,
        )
        started = time.monotonic()
        try:
            reply = await provider.call(prompt, ask.images, ask.spec, room)
        except AiError as exc:
            await self._after_error(r, exc, took(started))
            raise
        except BaseException:  # cancelled, or a bug: it may have been sent
            await self._spending.lost(r)
            raise
        await self._spending.settle(r, tokens_of(reply), took(started))
        return reply, took(started)

    async def _after_error(self, r: Reservation, exc: AiError, ms: int) -> None:
        if exc.kind in ("refusal", "truncated", "invalid_response"):
            await self._spending.settle(r, exc.tokens, ms)  # answered: billed
        elif not exc.sent or exc.status is not None:
            await self._spending.release(r)  # never left, or an error status
        else:
            await self._spending.lost(r)  # sent, nothing came back


@dataclass(frozen=True)
class Ask:
    task: str
    images: list[AiImage]
    spec: dict
    person_id: int | None
    group_id: str | None


def tokens_of(reply: Reply) -> tuple[int, int] | None:
    if reply.input_tokens is None and reply.output_tokens is None:
        return None
    return reply.input_tokens or 0, reply.output_tokens or 0


def took(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def bound(provider: Provider, images: list[AiImage], prompt: Prompt, spec: dict) -> int:
    """The most the input can count: each picture's bound, a token per byte of text and schema."""
    text = len(prompt.system.encode()) + len(prompt.user.encode())
    text += len(json.dumps(spec).encode())
    return sum(provider.image_tokens(i.width, i.height) for i in images) + text + EXTRA_INPUT


def retry_prompt(prompt: Prompt, problem: str) -> Prompt:
    """The same input plus what was wrong; the bad answer itself is never sent back."""
    note = f"Your last answer didn't fit the required format: {problem}"
    return replace(prompt, user=f"{prompt.user}\n\n{note}")
