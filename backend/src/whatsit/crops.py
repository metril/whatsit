"""Where on a photo an item's own picture is cut from, and cutting and shrinking it."""

import io

from PIL import Image

Box = tuple[float, float, float, float]  # left, top, width, height, each 0 to 1 of the photo

MIN_SIDE_PX = 64  # a smaller crop is not worth sending
MIN_LONG_SIDE_PX = 640  # a photo is never shrunk below this
CUT_QUALITY = 88
SHRINK_QUALITY = 82
SHRINK_STEP = 0.75

PAD = 0.08  # of the AI box's own width and height, on each side


def crop_of(box: Box | None, crop: Box | None) -> Box | None:
    """A person's crop as it is; else the AI's box with some room around it, kept inside the
    photo; else None, which means the whole photo."""
    if crop is not None:
        return crop
    if box is None:
        return None
    left, top, width, height = box
    x, y = width * PAD, height * PAD
    first_x, first_y = max(0.0, left - x), max(0.0, top - y)
    last_x, last_y = min(1.0, left + width + x), min(1.0, top + height + y)
    return (first_x, first_y, last_x - first_x, last_y - first_y)


class TooSmall(Exception):
    """The photo cannot be made small enough without going under MIN_LONG_SIDE_PX."""


def _encode(im: Image.Image, quality: int) -> bytes:
    out = io.BytesIO()
    clean = im.convert("RGB")
    clean.info = {}  # no comment, ICC or the like is carried over; no exif is passed either
    clean.save(out, "JPEG", quality=quality)
    return out.getvalue()


def cut(view: bytes, crop: Box) -> bytes | None:
    """The crop as a new JPEG without metadata; None when a side is under MIN_SIDE_PX.
    `view` must be a stored view picture: already upright, so no EXIF turning is applied."""
    with Image.open(io.BytesIO(view)) as im:
        im.load()
        width, height = im.size
        left, top, w, h = crop
        first_x, first_y = round(left * width), round(top * height)
        last_x, last_y = round((left + w) * width), round((top + h) * height)
        first_x, first_y = max(0, first_x), max(0, first_y)
        last_x, last_y = min(width, last_x), min(height, last_y)
        if last_x - first_x < MIN_SIDE_PX or last_y - first_y < MIN_SIDE_PX:
            return None
        return _encode(im.crop((first_x, first_y, last_x, last_y)), CUT_QUALITY)


def shrink(jpeg: bytes, target: int) -> bytes:
    """A re-encoded JPEG of at most target bytes, the long side cut by a quarter each time it
    is still too big. Raises TooSmall rather than go under MIN_LONG_SIDE_PX."""
    with Image.open(io.BytesIO(jpeg)) as opened:
        opened.load()
        im = opened.copy()
    while True:
        out = _encode(im, SHRINK_QUALITY)
        if len(out) <= target:
            return out
        width, height = im.size
        long_side = max(width, height)
        if long_side <= MIN_LONG_SIDE_PX:
            raise TooSmall
        ratio = max(MIN_LONG_SIDE_PX, round(long_side * SHRINK_STEP)) / long_side
        im = im.resize(
            (max(1, round(width * ratio)), max(1, round(height * ratio))),
            Image.Resampling.LANCZOS,
        )
