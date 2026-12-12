"""Sample photos made in code: no real pictures are kept in the repository."""

import io
import struct
import zlib

import pillow_heif
from PIL import Image

pillow_heif.register_heif_opener()


def halves(size=(200, 100), left=(220, 20, 20), right=(20, 20, 220)) -> Image.Image:
    """Left half one colour, right half another: turning it is easy to see."""
    im = Image.new("RGB", size, right)
    im.paste(Image.new("RGB", (size[0] // 2, size[1]), left), (0, 0))
    return im


def gps_exif(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    exif[0x010F] = "SecretCamera"
    exif[0x8825] = {1: "N", 2: (40.0, 26.0, 46.0), 3: "W", 4: (79.0, 58.0, 56.0)}
    return exif


def save(im: Image.Image, fmt: str, **options) -> bytes:
    out = io.BytesIO()
    im.save(out, fmt, **options)
    return out.getvalue()


def jpeg(size=(200, 100), *, exif=None, orientation=None, **options) -> bytes:
    if exif is None and orientation:
        exif = gps_exif(orientation)
    if exif is not None:
        options["exif"] = exif
    return save(halves(size), "JPEG", quality=90, **options)


def heic(size=(64, 48)) -> bytes:
    return save(halves(size), "HEIF")


def mpo(size=(64, 48)) -> bytes:
    first, second = halves(size), halves(size, left=(20, 220, 20), right=(220, 220, 20))
    return save(first, "MPO", save_all=True, append_images=[second])


def png16() -> bytes:
    return save(Image.new("I;16", (32, 32), 40000), "PNG")


def claiming(width: int, height: int) -> bytes:
    """A valid PNG that says it is width x height and holds almost nothing."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00"))
        + chunk(b"IEND", b"")
    )
