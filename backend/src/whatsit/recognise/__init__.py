"""Read a group's photos with the AI. Nothing here is used by upload or shooting."""

import asyncio
from dataclasses import replace

from whatsit.ai import AiError, prepare, to_unit
from whatsit.ai.client import Ai
from whatsit.recognise.prompt import SENDS, build, label
from whatsit.recognise.rules import clean_found, too_many
from whatsit.recognise.schema import Item, Recognised
from whatsit.recognise.tags import tags_for
from whatsit.schemas import Tag

__all__ = ["SENDS", "Item", "read", "tags_for"]


async def read(
    ai: Ai,
    photos: list[tuple[str, bytes]],
    tags: list[Tag],
    *,
    person_id: int | None,
    group_id: str | None,
) -> list[Item]:
    """`photos` are (photo id, view JPEG). Raises AiError or Paused; an empty list is "nothing"."""
    provider = ai.provider()
    images = [await asyncio.to_thread(prepare, view, provider) for _, view in photos]
    images = [label(n, i) for n, i in enumerate(images, 1)]
    prompt, codes = build(tags)
    got = await ai.generate(
        "recognise",
        images,
        prompt,
        Recognised,
        person_id=person_id,
        group_id=group_id,
        provider=provider,
    )
    found = got.value.items
    too_many(len(found))
    items: list[Item] = []
    for f in found:
        item = clean_found(f, codes)
        if item is None:
            continue
        if 1 <= f.photo <= len(photos):
            box = to_unit(f.box, got.box_style, images[f.photo - 1])
            item = replace(item, photo_id=photos[f.photo - 1][0], box=box)
        else:
            item = replace(item, photo_id=photos[0][0], box=None)
        items.append(item)
    if found and not items:
        raise AiError("invalid_response")
    return items
