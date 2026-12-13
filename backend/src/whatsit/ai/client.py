"""The only way to call an AI service: limit, reserve, call, settle, validate."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from whatsit.ai import provider_for as choose
from whatsit.ai.types import AiError, AiImage, BoxStyle, Prompt, Provider, Reply
from whatsit.schemas import PromptName
from whatsit.spending import Paused, Reservation, Spending

if TYPE_CHECKING:
    from whatsit.prompts import PromptStore
    from whatsit.schemas import FieldRules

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


def field_names(spec: dict) -> set[str]:
    """Every field name the schema itself declares."""
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                found.update(props)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec)
    return found


def mistakes(exc: ValidationError, names: set[str]) -> str:
    """Where and why, in our words: a key the model wrote is never repeated, nor its values."""
    out = []
    for e in exc.errors():
        where = ".".join(str(p) for p in e["loc"] if isinstance(p, int) or p in names)
        why = "unexpected field" if e["type"] == "extra_forbidden" else e["msg"]
        out.append(f"{where or 'answer'}: {why}")
    return "; ".join(out)


class Ai:
    def __init__(
        self,
        spending: Spending,
        settings,
        *,
        provider_for: Callable[..., Provider | None] = choose,
        prompts: "PromptStore | None" = None,
    ) -> None:
        self._spending = spending
        self._settings = settings
        self._provider_for = provider_for
        self._prompts = prompts  # None: the defaults in code

    @property
    def prompts(self) -> "PromptStore":
        """The store the settings screen edits."""
        if self._prompts is None:
            raise RuntimeError("no prompt store")
        return self._prompts

    def field_rules(self) -> "FieldRules":
        """What the admin says about each field, now."""
        from whatsit.schemas import FieldRules

        try:
            return FieldRules.model_validate(self._settings.get().field_rules)
        except ValueError:
            return FieldRules()

    def instructions(self, name: PromptName) -> str:
        """The editable words of a task now: the saved text, or the default."""
        if self._prompts is not None:
            return self._prompts.text(name)
        from whatsit.prompts import TASKS

        return TASKS[name].default

    def provider(self) -> Provider:
        """The chosen service now, for work that depends on it (picture size, box style)."""
        provider = self._provider_for(self._settings.get())
        if provider is None:
            raise Paused("ai_off")
        return provider

    async def generate[T: BaseModel](
        self,
        task: str,
        images: list[AiImage],
        prompt: Prompt,
        schema: type[T],
        *,
        person_id: int | None,
        group_id: str | None,
        provider: Provider | None = None,
    ) -> AiResult[T]:
        """`provider`: the one the pictures were made for, so a settings change cannot split it."""
        provider = provider or self.provider()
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
                fixed, current = True, retry_prompt(prompt, mistakes(exc, field_names(spec)))
                continue
            return AiResult(value, provider.model, provider.box_style, tokens_in, tokens_out, ms)

    async def _once(
        self, provider: Provider, ask: "Ask", prompt: Prompt, room: int
    ) -> tuple[Reply, int]:
        """One provider call with its own reservation and its own usage row."""
        r = await self._reserve(
            provider,
            ask,
            input_bound=bound(provider, ask.images, prompt, ask.spec),
            room=room,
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
        await finish(self._spending.settle(r, tokens_of(reply), took(started)))
        return reply, took(started)

    async def _reserve(self, provider: Provider, ask: "Ask", *, input_bound: int, room: int):
        """Reserve to the end: a caller cancelled meanwhile gets its row released, not left held."""
        job = asyncio.ensure_future(
            self._spending.reserve(
                person_id=ask.person_id,
                group_id=ask.group_id,
                task=ask.task,
                provider=provider,
                input_bound=input_bound,
                max_output=room,
            )
        )
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            await settle_through(job)
            if not job.cancelled() and job.exception() is None:
                await finish(self._spending.release(job.result()))  # nothing was sent
            raise

    async def _after_error(self, r: Reservation, exc: AiError, ms: int) -> None:
        if exc.kind in ("refusal", "truncated", "invalid_response"):
            await finish(self._spending.settle(r, exc.tokens, ms))  # answered: billed
        elif not exc.sent or exc.status is not None:
            await finish(self._spending.release(r))  # never left, or an error status
        else:
            await self._spending.lost(r)  # sent, nothing came back


async def settle_through(job: asyncio.Future) -> None:
    """Wait for `job` to end however often this task is cancelled. The caller re-raises once."""
    while not job.done():
        try:
            await asyncio.wait({job})
        except asyncio.CancelledError:
            continue


async def finish(work) -> None:
    """Run bookkeeping to the end even if the caller is cancelled; the cancel is then re-raised."""
    job = asyncio.ensure_future(work)
    try:
        await asyncio.shield(job)
    except asyncio.CancelledError:
        await settle_through(job)
        raise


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
