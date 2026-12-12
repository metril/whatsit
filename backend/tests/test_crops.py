import io
import os

import pytest
from pictures import gps_exif, jpeg, save
from PIL import Image

from whatsit.crops import MIN_SIDE_PX, TooSmall, cut, shrink


def noise(size: tuple[int, int]) -> bytes:
    """Hard to compress, so the JPEG is large."""
    im = Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3))
    return save(im, "JPEG", quality=95)


def test_tiny_crop_gives_none():
    view = jpeg((400, 400))
    assert MIN_SIDE_PX == 64
    assert cut(view, (0.1, 0.1, 0.1, 0.5)) is None  # 40 px wide
    assert cut(view, (0.1, 0.1, 0.5, 0.1)) is None


def test_cut_has_no_exif():
    out = cut(jpeg((400, 400), exif=gps_exif()), (0.25, 0.25, 0.5, 0.5))
    assert out is not None
    im = Image.open(io.BytesIO(out))
    assert im.format == "JPEG"
    assert im.size == (200, 200)
    assert len(im.getexif()) == 0
    assert "comment" not in im.info


def test_shrink_keeps_no_comment():
    out = shrink(jpeg((800, 600), comment=b"secret"), 10**9)
    assert "comment" not in Image.open(io.BytesIO(out)).info


def test_crop_outside_the_picture_is_clamped():
    view = jpeg((400, 400))
    whole = cut(view, (-0.5, -0.5, 2, 2))
    assert whole is not None
    assert Image.open(io.BytesIO(whole)).size == (400, 400)
    assert cut(view, (1.5, 1.5, 0.5, 0.5)) is None


def test_shrink_halves_until_it_fits():
    big = noise((1600, 1200))
    target = len(big) // 2
    out = shrink(big, target)
    assert len(out) <= target
    assert Image.open(io.BytesIO(out)).size[0] < 1600


def test_shrink_refuses_below_640():
    with pytest.raises(TooSmall):
        shrink(noise((700, 700)), 1000)


def test_shrink_tries_exactly_640_before_giving_up():
    pic = noise((800, 800))
    small = Image.open(io.BytesIO(pic)).resize((640, 640), Image.Resampling.LANCZOS)
    target = len(save(small, "JPEG", quality=82)) * 11 // 10
    out = shrink(pic, target)
    assert Image.open(io.BytesIO(out)).size == (640, 640)
