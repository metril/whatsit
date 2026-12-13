"""Barcodes and QR codes in a picture, and what a code can mean.

Reads only. A picture is untrusted, and so is every code in it: at most MAX_CODES are kept, as
plain short text. Nothing here talks to an AI.
"""

import io
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

import zxingcpp
from PIL import Image

from whatsit.settings import same_server

MAX_CODES = 10
MAX_LOOKUPS = 5  # product lookups for one group
MAX_TEXT = 200
MAX_PIXELS = 120_000_000
READ_PX = 2576  # a bigger picture is decoded smaller (JPEG), as the viewing picture is

_CONTROL = re.compile(r"[^\S ]|[\x00-\x1f\x7f-\x9f  ]")
_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_ASSET = re.compile(r"^[0-9]{1,9}(-[0-9]{1,9})*$")
_PRODUCTS = {
    zxingcpp.BarcodeFormat.EAN13: 13,
    zxingcpp.BarcodeFormat.EAN8: 8,
    zxingcpp.BarcodeFormat.UPCA: 12,
    zxingcpp.BarcodeFormat.UPCE: 8,
}


@dataclass(frozen=True)
class Code:
    format: str
    text: str


def _plain(text: str) -> str:
    """One line of printable text, no longer than MAX_TEXT."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:MAX_TEXT]


def read_codes(jpeg: bytes) -> list[Code]:
    """The codes in a picture, first found first, never more than MAX_CODES. Any trouble gives
    [] (a picture without codes is the usual case)."""
    try:
        with Image.open(io.BytesIO(jpeg), formats=("JPEG",)) as src:
            if not 0 < src.width * src.height <= MAX_PIXELS:
                return []
            ratio = READ_PX / max(src.size)
            src.draft("L", (round(src.width * ratio), round(src.height * ratio)))
            im = src.convert("L")
        found = zxingcpp.read_barcodes(im)
    except Exception:  # noqa: BLE001 - a picture that cannot be read has no codes
        return []
    out: list[Code] = []
    for barcode in found:
        text = _plain(barcode.text)
        code = Code(str(barcode.format), text)
        if text and code not in out:
            out.append(code)
        if len(out) >= MAX_CODES:
            break
    return out


def _check(digits: str) -> bool:
    """A GTIN's last digit, by the usual weights counted from the right."""
    total = sum(int(d) * (3 if n % 2 == 0 else 1) for n, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == int(digits[-1])


def _expand(upce: str) -> str:
    """UPC-E (number system, six digits, check) as the UPC-A it stands for."""
    system, d, check = upce[0], upce[1:7], upce[7]
    last = d[5]
    if last in "012":
        body = d[:2] + last + "0000" + d[2:5]
    elif last == "3":
        body = d[:3] + "00000" + d[3:5]
    elif last == "4":
        body = d[:4] + "00000" + d[4]
    else:
        body = d[:5] + "0000" + last
    return system + body + check


def product_code(code: Code) -> str | None:
    """The number to look a product up by: EAN-8/13 or UPC-A/E with a right check digit."""
    try:
        kind = zxingcpp.barcode_format_from_str(code.format)
    except Exception:  # noqa: BLE001 - not a format we know
        return None
    length = _PRODUCTS.get(kind)
    if length is None or len(code.text) != length or not code.text.isascii():
        return None
    if not code.text.isdigit():
        return None
    if kind == zxingcpp.BarcodeFormat.UPCE:
        if code.text[0] not in "01":
            return None
        full = _expand(code.text)
        return full if _check(full) else None
    return code.text if _check(code.text) else None


def homebox_link(text: str, homebox_url: str) -> tuple[Literal["entity", "asset"], str] | None:
    """What a link on the configured Homebox points at: a location or item (by id) or an asset
    (by its number). A link to anywhere else, or to anything else there, is nothing."""
    try:
        link, base = urlsplit(text.strip()), urlsplit(homebox_url.strip())
        if link.scheme not in ("http", "https") or not link.hostname:
            return None
        origin = f"{base.scheme}://{base.netloc}"
        if not same_server(f"{link.scheme}://{link.netloc}", origin) or link.username:
            return None
        prefix = base.path.rstrip("/")
        path = unquote(link.path)
        if prefix and not path.startswith(prefix + "/"):
            return None
        parts = path[len(prefix) :].strip("/").split("/")
    except ValueError:
        return None
    if len(parts) != 2:
        return None
    kind, ident = parts
    if kind in ("location", "item") and _ID.match(ident):
        return "entity", ident.lower()
    if kind == "a" and _ASSET.match(ident):
        return "asset", ident
    return None
