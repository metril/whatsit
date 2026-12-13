"""Read a group's photos again with what a person said was wrong."""

from whatsit.ai.client import Ai
from whatsit.recognise import read_pairs
from whatsit.recognise.schema import Item
from whatsit.schemas import Tag


async def correct(
    ai: Ai,
    photos: list[tuple[str, bytes]],
    tags: list[Tag] | None,
    current: dict,
    words: str,
    *,
    person_id: int,
    group_id: str,
    hints: list[str] | None = None,
) -> list[Item]:
    """`photos` are (photo id, view JPEG), `current` the draft's fields. One item or several; the
    same rules as a first read. Raises AiError or Paused; an empty list is "nothing to change"."""
    pairs = await read_pairs(
        ai,
        photos,
        tags,
        person_id=person_id,
        group_id=group_id,
        task="correct",
        correction=(current, words),
        hints=hints,
    )
    return [item for _, item in pairs]
