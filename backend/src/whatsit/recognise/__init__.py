"""Read a group's photos with the AI. Nothing here is used by upload or shooting."""

import asyncio
from dataclasses import replace

from whatsit.ai import AiError, prepare, to_unit
from whatsit.ai.client import Ai
from whatsit.compose import custom_block
from whatsit.recognise.lookup import hints_for
from whatsit.recognise.prompt import SENDS, build, label
from whatsit.recognise.rules import clean_found, too_many
from whatsit.recognise.schema import Found, Item, Recognised
from whatsit.recognise.tags import tags_for
from whatsit.schemas import Tag

__all__ = ["SENDS", "Item", "hints_for", "read", "read_pairs", "tags_for"]


async def read(
    ai: Ai,
    photos: list[tuple[str, bytes]],
    tags: list[Tag] | None,
    *,
    person_id: int | None,
    group_id: str | None,
    hints: list[str] | None = None,
) -> list[Item]:
    """`photos` are (photo id, view JPEG). Raises AiError or Paused; an empty list is "nothing"."""
    pairs = await read_pairs(ai, photos, tags, person_id=person_id, group_id=group_id, hints=hints)
    return [item for _, item in pairs]


async def read_pairs(
    ai: Ai,
    photos: list[tuple[str, bytes]],
    tags: list[Tag] | None,
    *,
    person_id: int | None,
    group_id: str | None,
    task: str = "recognise",
    correction: tuple[dict, str] | None = None,
    hints: list[str] | None = None,
) -> list[tuple[Found, Item]]:
    """`read`, with what the AI said before our rules beside what is kept. The photo check uses
    it, with its own `task` name in the usage table. `correction`, `hints`: see
    `prompt.build`."""
    provider = ai.provider()
    images = [await asyncio.to_thread(prepare, view, provider) for _, view in photos]
    images = [label(n, i) for n, i in enumerate(images, 1)]
    rules = ai.field_rules()
    custom = custom_block(rules)[1]
    prompt, codes = build(
        tags,
        correction,
        hints,
        text=ai.instructions("recognise"),
        correct_text=ai.instructions("correct") if correction is not None else None,
        rules=rules,
    )
    got = await ai.generate(
        task,
        images,
        prompt,
        Recognised,
        person_id=person_id,
        group_id=group_id,
        provider=provider,
    )
    found = got.value.items
    too_many(len(found))
    items: list[tuple[Found, Item]] = []
    for f in found:
        item = clean_found(f, codes, custom)
        if item is None:
            continue
        if 1 <= f.photo <= len(photos):
            box = to_unit(f.box, got.box_style, images[f.photo - 1])
            item = replace(item, photo_id=photos[f.photo - 1][0], box=box)
        else:
            item = replace(item, photo_id=photos[0][0], box=None)
        items.append((f, item))
    if found and not items:
        raise AiError("invalid_response")
    return items
