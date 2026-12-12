import io

import httpx
import pytest
import respx
from pictures import gps_exif, halves, save
from PIL import Image

from whatsit import services
from whatsit.ai import AiImage, prepare
from whatsit.ai import to_unit as unit
from whatsit.ai.providers.claude import Claude
from whatsit.ai.providers.gemini import Gemini

IMG = AiImage(b"", 200, 100)


def to_unit(box, style, image):
    got = unit(box, style, image)
    return got and tuple(pytest.approx(v) for v in got)


def test_boxes_to_unit():
    assert to_unit([20, 10, 120, 60], "pixels", IMG) == (0.1, 0.1, 0.5, 0.5)
    assert to_unit([100, 200, 600, 700], "yx1000", IMG) == (0.2, 0.1, 0.5, 0.5)
    # reversed corners are put in order
    assert to_unit([120, 60, 20, 10], "pixels", IMG) == (0.1, 0.1, 0.5, 0.5)
    assert to_unit([600, 700, 100, 200], "yx1000", IMG) == (0.2, 0.1, 0.5, 0.5)
    # partly outside is clamped to the picture
    assert to_unit([-50, -50, 100, 50], "pixels", IMG) == (0.0, 0.0, 0.5, 0.5)
    assert to_unit([150, 50, 900, 900], "pixels", IMG) == (0.75, 0.5, 0.25, 0.5)
    assert to_unit([500, 500, 5000, 5000], "yx1000", IMG) == (0.5, 0.5, 0.5, 0.5)
    # wholly outside, or under 1% wide or tall: nothing
    assert to_unit([300, 10, 400, 60], "pixels", IMG) is None
    assert to_unit([10, 10, 11, 60], "pixels", IMG) is None
    assert to_unit([10, 10, 100, 10], "pixels", IMG) is None
    assert to_unit([100, 100, 105, 600], "yx1000", IMG) is None
    # not four numbers, or no boxes asked for
    for bad in (
        [],
        [1, 2, 3],
        [1, 2, 3, 4, 5],
        [1, 2, 3, "4"],
        [True, 1, 2, 3],
        [float("nan"), 0, 5, 5],
    ):
        assert to_unit(bad, "pixels", IMG) is None
    assert to_unit(None, "pixels", IMG) is None  # type: ignore[arg-type]
    assert to_unit([0, 0, 10, 10], "none", IMG) is None


def test_prepared_picture_has_no_exif():
    view = save(halves((400, 200)), "JPEG", exif=gps_exif(), quality=95)
    assert Image.open(io.BytesIO(view)).getexif()  # the source does carry EXIF
    out = prepare(view, Gemini("m", "k"))
    with Image.open(io.BytesIO(out.jpeg)) as im:
        assert im.format == "JPEG"
        assert not im.getexif()
        assert "icc_profile" not in im.info and "comment" not in im.info
        assert im.size == (out.width, out.height) == (400, 200)


def test_prepare_shrinks_to_the_provider_and_never_enlarges():
    big = save(halves((3000, 1500)), "JPEG")
    out = prepare(big, Gemini("m", "k"))
    assert (out.width, out.height) == (2048, 1024)
    small = prepare(save(halves((300, 150)), "JPEG"), Claude("claude-opus-4-7"))
    assert (small.width, small.height) == (300, 150)


@respx.mock
async def test_send_still_returns_status_and_body():
    respx.get("https://svc.example.com/x").mock(
        return_value=httpx.Response(200, content=b"hi", headers={"X-Seen": "1"})
    )
    kw = {"name": "svc", "credential": "key"}
    assert await services.send("GET", "https://svc.example.com/x", **kw) == (200, b"hi")
    status, headers, body = await services.exchange("GET", "https://svc.example.com/x", **kw)
    assert (status, body, headers["x-seen"]) == (200, b"hi", "1")
