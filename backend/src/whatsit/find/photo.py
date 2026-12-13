"""The picture the AI sees for Find, made in memory from the raw upload. Nothing is written."""

import io

from PIL import Image, ImageOps

from whatsit.ai.images import prepare
from whatsit.ai.types import AiImage, Provider
from whatsit.pictures import FORMATS, VIEW_PX, pixels_allowed

HANDOFF_QUALITY = 95


class NotAPhoto(Exception):
    """The bytes are not a photo whatsit opens, or are too big to open safely."""


def ai_image(data: bytes, provider: Provider) -> AiImage:
    """Blocking: run it in a thread. See `view_jpeg`; then made to fit the provider."""
    return prepare(view_jpeg(data), provider)


def view_jpeg(data: bytes) -> bytes:
    """Blocking: run it in a thread. The format and size are checked from the header before the
    picture is decoded; it is turned upright by its EXIF, which is then dropped for good."""
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as src:
            if not pixels_allowed(src.format or "", src.width, src.height):
                raise NotAPhoto
            src.draft(None, (VIEW_PX, VIEW_PX))  # JPEG only: decode smaller
            src.load()
            upright = ImageOps.exif_transpose(src) or src
            upright.thumbnail((VIEW_PX, VIEW_PX), Image.Resampling.LANCZOS)
            if upright.mode in ("RGBA", "LA", "PA") or "transparency" in upright.info:
                rgba = upright.convert("RGBA")
                flat = Image.new("RGB", rgba.size, "white")
                flat.paste(rgba, mask=rgba.getchannel("A"))
                upright = flat
            plain = Image.new("RGB", upright.size)
            plain.paste(upright.convert("RGB"))  # a fresh picture: no info, EXIF or profile
        out = io.BytesIO()
        plain.save(out, "JPEG", quality=HANDOFF_QUALITY)
        return out.getvalue()
    except NotAPhoto:
        raise
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, OSError) and exc.errno is not None:
            raise
        raise NotAPhoto from None
