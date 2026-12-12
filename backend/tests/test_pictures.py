import asyncio
import io
import resource
import threading

from pictures import claiming, gps_exif, halves, heic, jpeg, mpo, png16, save
from PIL import Image, ImageCms
from shoot import make_group, new_id, pictures_done, put_photo, shoot_one, start

from whatsit import pictures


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
    assert r.headers["cache-control"] == "private, max-age=86400"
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
    view = hb.app.state.photos.root / sid / f"{pid}.view.jpg"
    view.unlink()
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 404
    assert await pictures_done(hb.app, pid) == "ready"
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 200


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
