"""The picture the AI sees: a fresh JPEG made from the view picture, with no EXIF or profile."""

import io

from PIL import Image

from whatsit.ai.types import AiImage, Provider

QUALITY = 88


def prepare(view: bytes, provider: Provider) -> AiImage:
    """Blocking: run it in a thread. Never enlarges."""
    with Image.open(io.BytesIO(view)) as src:
        src.load()
        pic = src.convert("RGB")
    w, h = provider.fit(*pic.size)
    w, h = min(w, pic.width), min(h, pic.height)
    if (w, h) != pic.size:
        pic = pic.resize((w, h), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    pic.save(out, "JPEG", quality=QUALITY)  # no exif=, icc_profile= or comment: none is written
    return AiImage(out.getvalue(), w, h)
