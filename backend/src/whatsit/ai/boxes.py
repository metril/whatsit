"""A box the AI drew, as 0 to 1 of the picture. One that makes no sense is dropped."""

import math

from whatsit.ai.types import AiImage, Box

MIN_SIDE = 0.01


def _number(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def to_unit(box: list[int], style: str, image: AiImage) -> Box | None:
    if style == "none" or not isinstance(box, list | tuple) or len(box) != 4:
        return None
    if not all(_number(v) for v in box):
        return None
    if style == "pixels":
        x1, y1, x2, y2 = box
        x1, x2 = x1 / image.width, x2 / image.width
        y1, y2 = y1 / image.height, y2 / image.height
    elif style == "yx1000":
        y1, x1, y2, x2 = (v / 1000 for v in box)
    else:
        return None
    left, right = sorted((min(max(x1, 0.0), 1.0), min(max(x2, 0.0), 1.0)))
    top, bottom = sorted((min(max(y1, 0.0), 1.0), min(max(y2, 0.0), 1.0)))
    width, height = right - left, bottom - top
    if width < MIN_SIDE or height < MIN_SIDE:
        return None
    return (left, top, width, height)
