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


def test_shrink_halves_until_it_fits():
    big = noise((1600, 1200))
    target = len(big) // 2
    out = shrink(big, target)
    assert len(out) <= target
    assert Image.open(io.BytesIO(out)).size[0] < 1600


def test_shrink_refuses_below_640():
    with pytest.raises(TooSmall):
        shrink(noise((700, 700)), 1000)
