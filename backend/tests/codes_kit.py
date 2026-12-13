"""Barcodes and QR codes drawn in code, as JPEG photos: no real pictures are kept."""

import io

import zxingcpp
from PIL import Image

FORMATS = {"ean13": zxingcpp.BarcodeFormat.EAN13, "qr": zxingcpp.BarcodeFormat.QRCode}


def drawn(text: str, kind: str = "qr", scale: int = 4) -> Image.Image:
    img = zxingcpp.create_barcode(text, FORMATS[kind]).to_image(scale=scale)
    height, width = img.shape
    return Image.frombuffer("L", (width, height), bytes(img))


def jpeg_of(im: Image.Image) -> bytes:
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=95)
    return out.getvalue()


def code_jpeg(text: str, kind: str = "qr") -> bytes:
    """A white page with one code on it."""
    code = drawn(text, kind)
    page = Image.new("L", (code.width + 80, code.height + 80), 255)
    page.paste(code, (40, 40))
    return jpeg_of(page)


def sheet_jpeg(texts: list[str], columns: int = 5) -> bytes:
    """Many QR codes on one page."""
    codes = [drawn(t) for t in texts]
    cell = max(max(c.size) for c in codes) + 40
    rows = -(-len(codes) // columns)
    page = Image.new("L", (cell * columns, cell * rows), 255)
    for n, code in enumerate(codes):
        page.paste(code, (n % columns * cell + 20, n // columns * cell + 20))
    return jpeg_of(page)
