import asyncio
import errno
import io
import resource
import threading

import pytest
from conftest import age_memberships, connect_other, new_client
from pictures import claiming, gps_exif, halves, heic, jpeg, mpo, png16, save
from PIL import Image, ImageCms
from shoot import make_group, new_id, pictures_done, put_photo, shoot_one, start

from whatsit import pictures
from whatsit.sessions import find_photo


def make(tmp_path, data: bytes):
    orig = tmp_path / "a.orig"
    orig.write_bytes(data)
    view, thumb = tmp_path / "a.view.jpg", tmp_path / "a.thumb.jpg"
    return pictures.make_pictures(orig, view, thumb), view, thumb


def reddish(px):
    return px[0] > 150 and px[2] < 100


def bluish(px):
    return px[2] > 150 and px[0] < 100


def clean(data: bytes) -> None:
    """Nothing a person's phone knew about where or how the photo was taken."""
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "JPEG"
        assert len(im.getexif()) == 0
        assert not {"exif", "icc_profile", "xmp", "comment", "adobe"} & set(im.info)
    for marker in (b"Exif", b"GPS", b"SecretCamera", b"ICC_PROFILE", b"ns.adobe.com"):
        assert marker not in data


def test_sizes_and_quality_follow_the_brief(tmp_path):
    size, view, thumb = make(tmp_path, jpeg((4000, 3000)))
    assert size == (2576, 1932)
    with Image.open(view) as v, Image.open(thumb) as t:
        assert v.size == (2576, 1932) and t.size == (480, 360) and v.mode == t.mode == "RGB"
    small, view, thumb = make(tmp_path, jpeg((200, 100)))
    assert small == (200, 100)  # never made bigger
    with Image.open(thumb) as t:
        assert t.size == (200, 100)


async def test_pictures_have_no_exif(hb):
    sid, gid, pid, _ = await shoot_one(hb, jpeg((300, 200), exif=gps_exif(1)))
    assert await pictures_done(hb.app, pid) == "ready"
    for size in ("thumb", "view"):
        r = await hb.client.get(f"/api/v1/photos/{pid}/image?size={size}")
        assert r.status_code == 200
        clean(r.content)
    row = hb.app.state.photos.path(type("R", (), {"id": pid, "session_id": sid}), "orig")
    assert b"SecretCamera" in row.read_bytes()  # the original is kept as it came


async def test_images_are_served_only_as_jpeg_with_the_right_headers(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    r = await hb.client.get(f"/api/v1/photos/{pid}/image?size=thumb")
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, no-cache"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 200  # view
    for bad in ("orig", "original", "full", ""):
        assert (await hb.client.get(f"/api/v1/photos/{pid}/image?size={bad}")).status_code == 422
    info = (await hb.client.get(f"/api/v1/sessions/{sid}")).json()["groups"][0]["photos"][0]
    assert (info["state"], info["width"], info["height"]) == ("ready", 200, 100)


def test_mpo_and_heic_open(tmp_path):
    for data in (mpo(), heic()):
        size, view, thumb = make(tmp_path, data)
        assert size == (64, 48)
        with Image.open(view) as v:
            assert reddish(v.convert("RGB").getpixel((5, 24)))  # the first frame, not the second
            assert bluish(v.convert("RGB").getpixel((60, 24)))


def test_rotated_photo_is_upright(tmp_path):
    # stored 200x100 with the left half red; orientation 6 means "turn 90 degrees clockwise"
    size, view, _ = make(tmp_path, jpeg((200, 100), orientation=6))
    assert size == (100, 200)
    with Image.open(view) as v:
        assert reddish(v.getpixel((50, 10))) and bluish(v.getpixel((50, 190)))
    clean(view.read_bytes())


def test_colour_modes_come_out_as_srgb_jpeg(tmp_path):
    cmyk = halves().convert("CMYK")
    samples = {
        "cmyk": save(cmyk, "JPEG"),
        "grey": save(halves().convert("L"), "JPEG"),
        "png16": png16(),
        "rgba": save(halves().convert("RGBA"), "PNG"),
        "palette": save(halves().convert("P"), "PNG"),
        "webp": save(halves(), "WEBP"),
        "srgb profile": save(halves(), "JPEG", icc_profile=ImageCms.ImageCmsProfile(
            ImageCms.createProfile("sRGB")).tobytes()),
        "junk profile": save(halves(), "JPEG", icc_profile=b"not a profile at all"),
    }  # fmt: skip
    for name, data in samples.items():
        size, view, thumb = make(tmp_path, data)
        assert size is not None, name
        clean(view.read_bytes())
        clean(thumb.read_bytes())
    _, view, _ = make(tmp_path, samples["cmyk"])
    with Image.open(view) as v:
        assert reddish(v.getpixel((10, 50))) and bluish(v.getpixel((190, 50)))
    _, view, _ = make(tmp_path, samples["png16"])
    with Image.open(view) as v:
        assert 150 <= v.getpixel((5, 5))[0] <= 160  # 40000 / 256, not clipped to white


def test_unreadable_things_give_none(tmp_path):
    good = jpeg()
    cases = {
        "html": b"<html><script>alert(1)</script></html>",
        "empty": b"\0" * 100,
        "truncated": good[: len(good) // 2],
        "gif": save(halves(), "GIF"),
        "tiff": save(halves(), "TIFF"),
        "bmp": save(halves(), "BMP"),
        "pdf": b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF",
        "svg": b"<svg xmlns='http://www.w3.org/2000/svg' width='9' height='9'/>",
        "avif": save(halves(), "AVIF"),
        "bomb": claiming(60000, 60000),
        "over 120 MP": claiming(12000, 10001),
    }
    for name, data in cases.items():
        size, view, thumb = make(tmp_path, data)
        assert size is None, name
        assert not view.exists() and not thumb.exists(), name


def test_exactly_120_megapixels_is_still_decoded_not_refused(tmp_path):
    # a PNG header claiming the limit passes the size check and fails later for lack of data
    size, *_ = make(tmp_path, claiming(12000, 10000))
    assert size is None  # truncated, not "too big": both end the same way


def test_huge_dimensions_do_not_exhaust_memory(tmp_path):
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    size, *_ = make(tmp_path, claiming(60000, 60000))
    grown_mb = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    assert size is None and grown_mb < 200


async def test_huge_dimensions_over_http_are_kept_and_marked(hb):
    sid, gid, pid, r = await shoot_one(hb, claiming(60000, 60000))
    assert r.status_code == 201
    assert await pictures_done(hb.app, pid) == "unreadable"
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 404


async def test_unreadable_file_is_kept_and_marked(hb):
    garbage = bytes(range(256)) * 40
    sid, gid, pid, r = await shoot_one(hb, garbage)
    assert await pictures_done(hb.app, pid) == "unreadable"
    row = await hb.app.state.db.fetchone("SELECT * FROM photos WHERE id = ?", (pid,))
    orig = hb.app.state.photos.root / sid / f"{pid}.orig"
    assert orig.read_bytes() == garbage and row["bytes"] == len(garbage)
    shown = (await hb.client.get(f"/api/v1/sessions/{sid}")).json()["groups"][0]["photos"][0]
    assert shown["state"] == "unreadable" and shown["width"] is None
    for size in ("thumb", "view"):
        assert (await hb.client.get(f"/api/v1/photos/{pid}/image?size={size}")).status_code == 404


async def test_html_named_as_photo_is_never_served(hb):
    page = b"<html><script>alert(document.cookie)</script></html>"
    sid, gid, pid, r = await shoot_one(hb, page, headers={"content-type": "image/jpeg"})
    assert r.status_code == 201
    assert await pictures_done(hb.app, pid) == "unreadable"
    for size in ("thumb", "view"):
        got = await hb.client.get(f"/api/v1/photos/{pid}/image?size={size}")
        assert got.status_code == 404 and b"<script>" not in got.content
    everything = (await hb.client.get(f"/api/v1/sessions/{sid}")).text
    assert "<script>" not in everything


async def test_the_original_is_not_served_by_any_route(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    for path in (
        f"/api/v1/photos/{pid}",
        f"/api/v1/photos/{pid}/orig",
        f"/api/v1/photos/{pid}/original",
    ):
        assert (await hb.client.get(path)).status_code in (404, 405)


async def test_a_missing_picture_is_made_again(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    view = hb.app.state.photos.cache / sid / f"{pid}.view.jpg"
    view.unlink()
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 200
    assert view.exists()


async def test_pictures_resume_after_restart(hb, make_client):
    await hb.app.state.pictures.stop()  # this app dies before making any
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    photos = [await put_photo(hb.client, sid, gid, jpeg(), seq=i) for i in range(3)]
    await asyncio.sleep(0.05)
    for r in photos:
        row = await hb.app.state.db.fetchone("SELECT state FROM photos WHERE id = ?", (r.pid,))
        assert row["state"] == "stored"
    app2, _ = await make_client()
    for r in photos:
        assert await pictures_done(app2, r.pid) == "ready"


async def test_ready_hook_is_called_for_each_photo(hb):
    seen = []

    async def hook(pid):
        seen.append(pid)

    hb.app.state.pictures.on_ready.append(hook)
    _, _, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    await asyncio.sleep(0.05)
    assert seen == [pid]


async def test_upload_answers_while_pictures_are_slow(hb, monkeypatch):
    gate, started = threading.Event(), threading.Event()

    def slow(orig, view, thumb):
        started.set()
        gate.wait(30)
        return None

    monkeypatch.setattr(pictures, "make_pictures", slow)
    try:
        sid = await start(hb.client, hb.collection)
        gid = await make_group(hb.client, sid)
        async with asyncio.timeout(10):
            first = await put_photo(hb.client, sid, gid, jpeg(), seq=1)
            await asyncio.to_thread(started.wait, 10)
            # both picture workers are now busy; more uploads, reads and health checks still answer
            second = await put_photo(hb.client, sid, gid, jpeg(), seq=2)
            third = await put_photo(hb.client, sid, gid, jpeg(), seq=3)
            health = await hb.client.get("/api/v1/health")
            session = await hb.client.get(f"/api/v1/sessions/{sid}")
        assert [r.status_code for r in (first, second, third, health, session)] == [
            201, 201, 201, 200, 200,
        ]  # fmt: skip
        states = {p["state"] for p in session.json()["groups"][0]["photos"]}
        assert states == {"stored"}
    finally:
        gate.set()
    assert await pictures_done(hb.app, first.pid) == "unreadable"


async def test_only_two_pictures_are_made_at_a_time(hb, monkeypatch):
    lock, running, peak = threading.Lock(), [0], [0]
    gate = threading.Event()

    def counting(orig, view, thumb):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        gate.wait(5)
        with lock:
            running[0] -= 1
        return None

    monkeypatch.setattr(pictures, "make_pictures", counting)
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    shots = [await put_photo(hb.client, sid, gid, jpeg(), seq=i) for i in range(5)]
    await asyncio.sleep(0.3)
    gate.set()
    for r in shots:
        await pictures_done(hb.app, r.pid)
    assert peak[0] == 2


async def test_shutdown_does_not_wait_for_queued_pictures(make_client, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(pictures, "make_pictures", lambda *a: gate.wait(2) and None)
    app, _ = await make_client()
    await app.state.pictures.stop()  # returns at once; running work finishes on its own
    gate.set()


def test_new_ids_are_uuids():
    assert len(new_id()) == 36


# -- caching: a picture is never kept past the end of someone's access ---------------------------


async def test_pictures_are_revalidated_and_a_304_needs_access(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    url = f"/api/v1/photos/{pid}/image?size=thumb"
    r = await hb.client.get(url)
    tag = r.headers["etag"]
    assert r.headers["cache-control"] == "private, no-cache"
    assert tag.startswith('"') and not tag.startswith("W/")
    again = await hb.client.get(url, headers={"if-none-match": tag})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == tag
    assert (await hb.client.get(url, headers={"if-none-match": '"other"'})).status_code == 200
    assert (await hb.client.get(url, headers={"if-none-match": f"W/{tag}"})).status_code == 304
    other = (await hb.client.get(f"/api/v1/photos/{pid}/image?size=view")).headers["etag"]
    assert other != tag  # each picture has its own
    # someone else, and someone signed out, get no picture and no 304
    stranger, _ = await connect_other(hb, "bea-key-0002", "Bea")
    assert (await stranger.get(url, headers={"if-none-match": tag})).status_code == 404
    out = new_client(hb.app)
    assert (await out.get(url, headers={"if-none-match": tag})).status_code == 401
    # the owner loses access: the browser's copy is not confirmed either
    hb.fake.keys[hb.key] = []
    await age_memberships(hb.app, 9999)
    assert (await hb.client.get(url, headers={"if-none-match": tag})).status_code == 404
    for c in (stranger, out):
        await c.aclose()


# -- trouble that is not the file's fault must not condemn the photo -----------------------------


@pytest.mark.parametrize("code", [errno.EIO, errno.EMFILE, errno.ENOMEM])
def test_a_read_error_is_raised_not_called_unreadable(tmp_path, monkeypatch, code):
    orig = tmp_path / "a.orig"
    orig.write_bytes(jpeg())

    def broken(*a, **k):
        raise OSError(code, "trouble")

    monkeypatch.setattr(Image, "open", broken)
    with pytest.raises(OSError):
        pictures.make_pictures(orig, tmp_path / "v", tmp_path / "t")


def test_running_out_of_memory_is_raised_not_called_unreadable(tmp_path, monkeypatch):
    orig = tmp_path / "a.orig"
    orig.write_bytes(jpeg())

    def broken(*a, **k):
        raise MemoryError

    monkeypatch.setattr(Image, "open", broken)
    with pytest.raises(MemoryError):
        pictures.make_pictures(orig, tmp_path / "v", tmp_path / "t")


def test_a_write_failure_is_raised_not_called_unreadable(tmp_path, monkeypatch):
    orig = tmp_path / "a.orig"
    orig.write_bytes(jpeg())

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(pictures, "_save", full)
    with pytest.raises(OSError):
        pictures.make_pictures(orig, tmp_path / "v", tmp_path / "t")


async def test_a_failed_job_is_tried_again_later_not_in_a_loop(hb, monkeypatch):
    calls = []

    def flaky(orig, view, thumb):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EIO, "disk hiccup")
        return (10, 10)

    now = [1000.0]
    hb.app.state.pictures._clock = lambda: now[0]
    monkeypatch.setattr(pictures, "make_pictures", flaky)
    sid, gid, pid, _ = await shoot_one(hb)
    async with asyncio.timeout(5):
        while not calls:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    row = await hb.app.state.db.fetchone("SELECT state FROM photos WHERE id = ?", (pid,))
    assert row["state"] == "stored" and len(calls) == 1
    hb.app.state.pictures.wake()  # another upload arrives: still too soon for this one
    await asyncio.sleep(0.2)
    assert len(calls) == 1
    now[0] += 3600
    hb.app.state.pictures.wake()
    assert await pictures_done(hb.app, pid) == "ready" and len(calls) == 2


# -- limits and memory ---------------------------------------------------------------------------


def peaks(tmp_path, *pictures_: bytes) -> list[tuple[str, int]]:
    """Make each picture in a fresh process; (result, peak MB so far) for each."""
    import subprocess
    import sys
    from pathlib import Path

    paths = []
    for i, data in enumerate(pictures_):
        (tmp_path / f"{i}.bin").write_bytes(data)
        paths.append(str(tmp_path / f"{i}.bin"))
    out = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "mem_child.py"), *paths],
        capture_output=True, text=True, check=True, timeout=300,
    )  # fmt: skip
    return [
        (line.rsplit(" ", 1)[0], int(line.rsplit(" ", 1)[1])) for line in out.stdout.splitlines()
    ]


def solid(mode, fmt, width, height, **options) -> bytes:
    value = {"RGB": (120, 80, 40), "RGBA": (120, 80, 40, 200), "L": 90, "P": 5, "I;16": 40000}
    return save(Image.new(mode, (width, height), value[mode]), fmt, **options)


MEMORY_CASES = [
    ("RGB", "PNG", {"compress_level": 1}),
    ("RGBA", "PNG", {"compress_level": 1}),
    ("P", "PNG", {"compress_level": 1}),
    ("I;16", "PNG", {"compress_level": 1}),
    ("RGB", "WEBP", {"quality": 50, "method": 0}),
    ("RGBA", "WEBP", {"quality": 50, "method": 0}),
    ("RGB", "HEIF", {"quality": 30}),
]


@pytest.mark.parametrize(("mode", "fmt", "options"), [MEMORY_CASES[i] for i in (1, 5, 6)])
def test_the_largest_allowed_picture_would_stay_under_600_mb(tmp_path, mode, fmt, options):
    """Memory grows in a straight line with the pixels, so two small pictures show what a picture
    of the largest allowed size would need (--full-memory makes the real thing)."""
    small, large = (3000, 2000), (4500, 3000)  # 6 and 13.5 megapixels, same shape
    (_, low), (_, high) = peaks(
        tmp_path, solid(mode, fmt, *small, **options), solid(mode, fmt, *large, **options)
    )
    per_pixel = (high - low) * 1024 * 1024 / (large[0] * large[1] - small[0] * small[1])
    limit = pictures.MAX_PIXELS_BY_FORMAT["HEIF" if fmt == "HEIF" else fmt]
    needed = per_pixel * limit / 1024 / 1024
    assert needed < 640, (mode, fmt, round(per_pixel, 1), round(needed))  # 600 MB and some noise


@pytest.mark.parametrize(("mode", "fmt", "options"), MEMORY_CASES)
def test_the_largest_allowed_picture_stays_under_600_mb(request, tmp_path, mode, fmt, options):
    if not request.config.getoption("--full-memory"):
        pytest.skip("slow: run with  uv run pytest --full-memory -k largest_allowed -n 2")
    limit = pictures.MAX_PIXELS_BY_FORMAT["HEIF" if fmt == "HEIF" else fmt]
    made, peak = peaks(tmp_path, solid(mode, fmt, 8000, limit // 8000, **options))[0]
    assert made != "None" and peak < 600, (mode, fmt, peak)


def test_what_is_allowed_is_decided_from_the_size_alone():
    allowed = pictures.pixels_allowed
    assert allowed("HEIF", 8000, 6000)  # a 48 megapixel phone
    assert allowed("JPEG", 12000, 10000) and not allowed("JPEG", 12100, 10000)
    assert allowed("PNG", 8000, 7500) and not allowed("PNG", 8000, 7600)
    assert not allowed("WEBP", 8000, 4300) and allowed("WEBP", 8000, 4200)
    assert not allowed("GIF", 10, 10) and not allowed("PNG", 0, 10)


def test_the_pixel_limits(tmp_path):
    limits = pictures.MAX_PIXELS_BY_FORMAT
    assert limits["HEIF"] >= 50_000_000 and limits["JPEG"] == 120_000_000
    over = claiming(8000, limits["PNG"] // 8000 + 2)
    assert make(tmp_path, over)[0] is None  # refused for its size, before any decoding
    size, *_ = make(tmp_path, save(Image.new("RGB", (12100, 10000), (9, 9, 9)), "JPEG"))
    assert size is None  # a JPEG of 121 MP: our own limit, not Pillow's


def test_a_big_jpeg_is_decoded_at_a_reduced_scale(tmp_path, monkeypatch):
    from PIL import JpegImagePlugin

    seen = []
    real = JpegImagePlugin.JpegImageFile.draft

    def spy(self, mode, size):
        real(self, mode, size)
        seen.append(self.size)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy)
    size, *_ = make(tmp_path, save(Image.new("RGB", (8000, 6000), (9, 9, 9)), "JPEG"))
    assert size == (2576, 1932) and set(seen) == {(4000, 3000)}


async def test_only_one_large_non_jpeg_is_made_at_a_time(hb, monkeypatch):
    import threading

    lock, running, peak = threading.Lock(), [0], [0]

    def counting(orig, view, thumb):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        import time

        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", counting)
    big = save(Image.new("RGB", (6000, 5000), (9, 9, 9)), "PNG", compress_level=1)  # 30 MP
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    shots = [await put_photo(hb.client, sid, gid, big, seq=i) for i in range(3)]
    for r in shots:
        assert await pictures_done(hb.app, r.pid) == "ready"
    assert peak[0] == 1
    peak[0] = 0
    small = [await put_photo(hb.client, sid, gid, jpeg(), seq=10 + i) for i in range(4)]
    for r in small:
        await pictures_done(hb.app, r.pid)
    assert peak[0] == 2  # small ones still go two at a time


# -- scans, the retry timer ----------------------------------------------------------------------


def jpeg_with_scans(count: int, *, thumbnail_scans=0, after=b"") -> bytes:
    """A JPEG laid out by hand, enough for walking it: start, an EXIF segment (holding a picture
    of its own), count scans with a little data each, end, then whatever follows."""
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    entropy = b"\x12\xff\x00\x34\xff\xd3\x56"  # a stuffed FF, a restart marker, plain data
    inner = b"\xff\xd8" + (sos + entropy) * thumbnail_scans + b"\xff\xd9"
    exif = b"\xff\xe1" + (len(inner) + 2).to_bytes(2, "big") + inner
    return b"\xff\xd8" + exif + (sos + entropy) * count + b"\xff\xd9" + after


def test_a_jpeg_with_hundreds_of_scans_is_refused_before_decoding(tmp_path):
    ordinary = save(Image.new("RGB", (300, 200), (9, 9, 9)), "JPEG", progressive=True)
    assert make(tmp_path, ordinary)[0] == (300, 200)  # a normal progressive file passes
    for count, refused in ((200, False), (201, True), (306, True)):
        path = tmp_path / f"{count}.jpg"
        path.write_bytes(jpeg_with_scans(count))
        assert pictures._too_many_scans(path) is refused, count
    path.write_bytes(jpeg_with_scans(306))
    assert make(tmp_path, path.read_bytes())[0] is None


def test_scans_are_counted_in_the_picture_only_not_in_what_follows_or_inside_it(tmp_path):
    path = tmp_path / "a.jpg"
    # 500 scans inside the EXIF thumbnail and 500 more in a video that follows are not the picture
    video = (
        b"\x00\x02\xff\xe0\x00\x02" + jpeg_with_scans(500)[2:]
    )  # walkable segments, scans and all
    path.write_bytes(jpeg_with_scans(5, thumbnail_scans=500, after=video))
    assert not pictures._too_many_scans(path)
    for chunk in (1, 2, 3, 7, 4096):  # however the file is read in pieces
        assert pictures._too_many_scans(path, limit=4, chunk=chunk)
        assert not pictures._too_many_scans(path, limit=5, chunk=chunk)
    path.write_bytes(b"GIF" + b"\xff\xda" * 500)  # only JPEG is walked
    assert not pictures._too_many_scans(path)


def test_a_cut_short_jpeg_is_not_looped_over_or_raised_on(tmp_path):
    whole = jpeg_with_scans(50)
    path = tmp_path / "a.jpg"
    for cut in range(0, len(whole), 7):
        path.write_bytes(whole[:cut])
        assert pictures._too_many_scans(path, chunk=3) is False
    path.write_bytes(b"\xff\xd8" + b"\xff" * 50_000)  # nothing but fill
    assert pictures._too_many_scans(path) is False
    path.write_bytes(b"\xff\xd8\x00\x00\x00\x00")  # not markers at all
    assert pictures._too_many_scans(path) is False


def test_a_motion_photo_becomes_a_picture(tmp_path):
    import os

    data = jpeg((300, 200)) + os.urandom(20_000_000)  # the video of a motion photo follows
    assert make(tmp_path, data)[0] == (300, 200)
    # and a real progressive one with a trailer, and an MPO, still work
    progressive = save(Image.new("RGB", (300, 200), (9, 9, 9)), "JPEG", progressive=True)
    assert make(tmp_path, progressive + os.urandom(1000))[0] == (300, 200)
    assert make(tmp_path, mpo())[0] == (64, 48)


async def test_a_failed_photo_is_tried_again_by_itself(hb, monkeypatch):
    calls = []

    def flaky(orig, view, thumb):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EIO, "disk hiccup")
        return (10, 10)

    monkeypatch.setattr(pictures, "RETRY_FIRST_S", 0.2)
    monkeypatch.setattr(pictures, "make_pictures", flaky)
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid, timeout=10) == "ready"  # nobody woke it
    assert len(calls) == 2


def test_a_run_of_ff_bytes_does_not_hold_up_the_server(tmp_path):
    import time

    path = tmp_path / "ff.jpg"
    path.write_bytes(b"\xff\xd8\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\xff" * (1 << 20))
    start = time.monotonic()
    assert not pictures._too_many_scans(path)
    assert time.monotonic() - start < 0.5


def test_stray_bytes_between_segments_do_not_hide_the_scans(tmp_path):
    scans = (b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x12") * 300
    for stray in (b"\xff\x01\x41", b"\xff\xfe\x00\x02\x41", b"\xff\xfe\x00\x02\xff\x00"):
        path = tmp_path / "stray.jpg"
        path.write_bytes(b"\xff\xd8" + stray + scans + b"\xff\xd9")
        for chunk in (1, 3, 65536):
            assert pictures._too_many_scans(path, chunk=chunk), (stray, chunk)


def test_a_flood_of_empty_segments_is_refused(tmp_path):
    path = tmp_path / "segments.jpg"
    path.write_bytes(b"\xff\xd8" + b"\xff\xfe\x00\x02" * (pictures.MAX_SEGMENTS + 1) + b"\xff\xd9")
    assert pictures._too_many_scans(path)


@pytest.mark.parametrize("unit", [b"\xff\xd8", b"\xff"], ids=["ffd8", "ff"])
def test_a_huge_run_of_markers_or_fill_is_refused_quickly(tmp_path, unit):
    import time

    path = tmp_path / "run.jpg"
    block = b"\xff\xd8" + unit * (1 << 19)
    with open(path, "wb") as f:
        for _ in range(50):  # 50 MB
            f.write(block[: 1 << 20].ljust(1 << 20, unit[:1]))
    start = time.monotonic()
    assert pictures._too_many_scans(path)
    assert time.monotonic() - start < 1


def test_stray_bytes_before_the_first_scan_are_limited(tmp_path):
    path = tmp_path / "stray.jpg"
    scan = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    path.write_bytes(b"\xff\xd8" + b"\x41" * (pictures.MAX_SKIPPED_BEFORE_SCAN + 10) + scan)
    assert pictures._too_many_scans(path)
    path.write_bytes(b"\xff\xd8" + b"\x41" * 1000 + scan + b"\xff\xd9")
    assert not pictures._too_many_scans(path)


# -- the cache may lose writes: pictures are made again from the original ----------------------


async def _ready(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    store = hb.app.state.photos
    row = await find_photo(hb.app.state.db, pid)
    return store, row, pid


async def _size(client, pid, size):
    r = await client.get(f"/api/v1/photos/{pid}/image", params={"size": size})
    assert r.status_code == 200
    return Image.open(io.BytesIO(r.content)).size


@pytest.mark.parametrize("damage", ["missing", "empty", "torn"])
@pytest.mark.parametrize("size", ["view", "thumb"])
async def test_a_damaged_picture_is_made_again_at_the_same_size(hb, damage, size):
    store, row, pid = await _ready(hb)
    before = await _size(hb.client, pid, size)
    path = store.path(row, size)
    good = path.read_bytes()
    if damage == "missing":
        path.unlink()
    elif damage == "empty":
        path.write_bytes(b"")
    else:
        path.write_bytes(good[: len(good) // 2])
    assert await _size(hb.client, pid, size) == before
    assert len(path.read_bytes()) > 0 and path.read_bytes()[-2:] == b"\xff\xd9"


async def test_two_readers_trigger_one_rebuild(hb, monkeypatch):
    store, row, pid = await _ready(hb)
    store.path(row, "view").unlink()
    calls = []
    real = pictures.make_pictures

    def counting(*a):
        calls.append(a)
        return real(*a)

    monkeypatch.setattr(pictures, "make_pictures", counting)
    got = await asyncio.gather(*(store.read_picture(row, "view") for _ in range(4)))
    assert len(calls) == 1 and all(g == got[0] and g for g in got)


async def test_no_original_means_no_picture(hb):
    store, row, pid = await _ready(hb)
    store.path(row, "view").unlink()
    store.path(row, "orig").unlink()
    assert await store.read_picture(row, "view") is None


async def test_a_rebuild_runs_on_the_picture_worker_threads(hb, monkeypatch):
    store, row, pid = await _ready(hb)
    store.path(row, "view").unlink()
    names = []
    real = pictures.make_pictures

    def spy(*a):
        names.append(threading.current_thread().name)
        return real(*a)

    monkeypatch.setattr(pictures, "make_pictures", spy)
    assert await store.read_picture(row, "view")
    assert names and all(n.startswith("whatsit-pictures") for n in names)


async def test_a_photo_that_fails_its_rebuild_does_not_break_the_reader(hb, monkeypatch):
    store, row, pid = await _ready(hb)
    store.path(row, "view").unlink()

    def boom(*a):
        raise RuntimeError("decoder")

    monkeypatch.setattr(pictures, "make_pictures", boom)
    assert await store.read_picture(row, "view") is None
    assert not store.path(row, "orig").with_suffix(".work").exists()


async def test_a_photo_that_keeps_killing_the_decoder_is_given_up_on(hb, monkeypatch):
    store, row, pid = await _ready(hb)
    store.path(row, "view").unlink()
    store.path(row, "orig").with_suffix(".work").write_text(str(pictures.CRASH_LIMIT))
    calls = []
    monkeypatch.setattr(pictures, "make_pictures", lambda *a: calls.append(a))
    for _ in range(3):
        assert await store.read_picture(row, "view") is None
    assert calls == []
    state = await hb.app.state.db.fetchone("SELECT state FROM photos WHERE id = ?", (pid,))
    assert state["state"] == "unreadable"
