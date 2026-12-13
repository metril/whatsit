"""Pictures made from an original: the only images anyone is ever shown.

Everything here is untrusted input. Only photo formats are opened, nothing over 120 megapixels is
decoded, and what comes out is always a fresh JPEG: upright, sRGB, with no EXIF, GPS, colour
profile or comment. The original is never changed.
"""

import asyncio
import contextlib
import io
import json
import logging
import mmap
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pillow_heif
from PIL import (  # noqa: F401 - the plugins for FORMATS, and only those, are loaded
    Image,
    ImageCms,
    JpegImagePlugin,
    MpoImagePlugin,
    PngImagePlugin,
    WebPImagePlugin,
)

from whatsit.codes import read_codes
from whatsit.db import Database
from whatsit.photos import PhotoRef, PhotoStore

log = logging.getLogger(__name__)

VIEW_PX, VIEW_QUALITY = 2576, 88
THUMB_PX, THUMB_QUALITY = 480, 80
MAX_PIXELS = 120_000_000
# Largest picture decoded, by format. A JPEG is decoded at a reduced scale, so it may be large.
# The others are decoded whole, so these keep one picture under about 600 MB (measured, see the
# report): PNG 4.8 to 8.6 bytes a pixel, WebP 17, HEIC 7.
MAX_PIXELS_BY_FORMAT = {"JPEG": MAX_PIXELS, "MPO": MAX_PIXELS, "HEIF": 80_000_000}
MAX_PIXELS_BY_FORMAT |= {"PNG": 60_000_000, "WEBP": 34_000_000}
BIG_PIXELS = 25_000_000  # a non-JPEG over this is made on its own
FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")  # photos only (JPEG opens MPO too). No GIF, TIFF, EPS
WORKERS = 2
CRASH_LIMIT = 2  # a photo that was being made at this many process deaths is given up on

pillow_heif.register_heif_opener()
# Pillow warns above this and refuses above twice this; the explicit check below is stricter.
Image.MAX_IMAGE_PIXELS = 2 * MAX_PIXELS

_SRGB = ImageCms.createProfile("sRGB")
_WIDE = ("I;16", "I;16L", "I;16B", "I;16N", "I")


_TURN = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _indexed(im: Image.Image) -> Image.Image:
    """Palette and 1-bit pictures cannot be shrunk well: widen them first (they are small)."""
    if im.mode == "1":
        return im.convert("L")
    if im.mode in ("P", "PA"):
        return im.convert("RGBA" if "transparency" in im.info or im.mode == "PA" else "RGB")
    return im


def _flatten(im: Image.Image) -> Image.Image:
    """Down to 8 bits and no transparency, so what is left is L, RGB or CMYK. Runs on the
    already shrunk picture, never on a full-size one."""
    if im.mode in _WIDE:
        return im.point(lambda v: v * (1 / 256)).convert("L")
    if im.mode in ("RGBA", "LA"):
        rgba = im.convert("RGBA")
        page = Image.new("RGB", rgba.size, (255, 255, 255))
        page.paste(rgba, mask=rgba.getchannel("A"))
        return page
    return im


def _srgb(im: Image.Image, icc: bytes | None) -> Image.Image:
    """sRGB pixels. A profile that cannot be read is ignored: the picture is shown as sRGB."""
    if im.mode == "L":
        return im.convert("RGB")
    if icc:
        try:
            profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            described = ImageCms.getProfileDescription(profile) or ""
            if im.mode == "CMYK" or "srgb" not in described.lower():
                out = ImageCms.profileToProfile(im, profile, _SRGB, outputMode="RGB")
                if out is not None:
                    return out
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            pass
    return im.convert("RGB")


def _save(im: Image.Image, target: Path, quality: int) -> None:
    """Written beside the target, flushed, then renamed: a half-written picture is never served."""
    im.info = {}
    tmp = target.with_name(f"{target.name}.{secrets.token_hex(6)}.part")
    try:
        for attempt in (1, 2):  # a clean-up may remove the empty folder just made
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with open(tmp, "wb") as f:
                    im.save(f, "JPEG", quality=quality, optimize=True)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, target)
                break
            except FileNotFoundError:
                if attempt == 2:
                    raise
    finally:
        tmp.unlink(missing_ok=True)


def _own_fault(exc: BaseException) -> bool:
    """False for trouble that is not the file's: a system error (EIO, too many open files) or
    memory. Pillow's own format errors carry no errno."""
    if isinstance(exc, MemoryError):
        return False
    return not (isinstance(exc, OSError) and exc.errno is not None)


def make_pictures(orig: Path, view: Path, thumb: Path) -> tuple[int, int] | None:
    """Make the view and thumbnail. Returns the view's size, or None if the file cannot be opened.

    Only problems with the file itself give None. A read error, running out of memory or a full
    disk is raised, so the photo is not given up on for something that may pass.
    """
    try:
        if _too_many_scans(orig):  # before decoding: it could take hours
            return None
        with Image.open(orig, formats=FORMATS) as src:
            if not pixels_allowed(src.format or "", src.width, src.height):
                return None
            icc = src.info.get("icc_profile")
            turn = _TURN.get(src.getexif().get(0x0112, 1))
            # JPEG only: decode at a smaller scale when the photo is much bigger than the view.
            ratio = VIEW_PX / max(src.size)
            src.draft(None, (round(src.width * ratio), round(src.height * ratio)))
            src.load()
            im = _indexed(src)
            # Shrink first, in place of the full-size copies that turning and flattening would
            # make. The square bound is the same whichever way the photo is turned.
            im.thumbnail((VIEW_PX, VIEW_PX), Image.Resampling.LANCZOS, reducing_gap=3.0)
            im.load()
        if turn is not None:
            im = im.transpose(turn)
        im = _srgb(_flatten(im), icc)
    except Exception as exc:  # noqa: BLE001
        if not _own_fault(exc):
            raise
        return None  # anything else about the file means "cannot be opened"
    small = im.copy()
    small.thumbnail((THUMB_PX, THUMB_PX), Image.Resampling.LANCZOS, reducing_gap=3.0)
    _save(im, view, VIEW_QUALITY)
    _save(small, thumb, THUMB_QUALITY)
    return im.size


# -- the worker ----------------------------------------------------------------------------------


def _lower_priority() -> None:
    """Picture threads give way to the thread that answers requests (Linux: nice is per thread)."""
    with contextlib.suppress(OSError, AttributeError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)


_MISSING = object()
_STOPPED = object()
MAX_SCANS = 200  # a progressive JPEG with more scans than this can take hours to decode


_MARKER = re.compile(rb"\xff[\x02-\xcf\xd8-\xfe]")  # FF then a real marker: not 00, 01, RSTn or FF
MAX_SEGMENTS = 5000


MAX_SKIPPED_BEFORE_SCAN = 1 << 16  # bytes that are no segment, before the first scan


def _too_many_scans(path: Path, limit: int = MAX_SCANS, chunk: int = 1 << 20) -> bool:
    """Walk a JPEG's markers, without decoding it, and count the scans of the picture itself.

    Segments are skipped by their length (so a picture inside EXIF is not counted), bytes
    between segments are skipped to the next real marker, and the walk ends at the picture's
    own end marker, so what follows it (the video of a motion photo, a second MPO image) is
    not counted. More than `limit` scans, MAX_SEGMENTS markers, or MAX_SKIPPED_BEFORE_SCAN
    stray bytes before the first scan is refused. The file is searched in windows of `chunk`
    bytes, so no single step runs long. A file that stops early is not refused here: the
    decoder will say what is wrong with it."""
    scans = segments = skipped = 0
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return False
        try:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:
            return False
        with mm:
            end, pos = len(mm), 2
            while pos < end:
                found = None
                start = pos
                while start < end:  # look for a marker, a window at a time
                    found = _MARKER.search(mm, start, min(end, start + chunk + 1))
                    if found or start + chunk >= end:
                        break
                    start += chunk
                    if scans == 0 and start - pos > MAX_SKIPPED_BEFORE_SCAN:
                        return True
                if not found:
                    return scans == 0 and end - pos > MAX_SKIPPED_BEFORE_SCAN
                if scans == 0:
                    skipped += found.start() - pos
                    if skipped > MAX_SKIPPED_BEFORE_SCAN:
                        return True
                code = mm[found.end() - 1]
                pos = found.end()
                if code == 0xD9:
                    return False  # the end of the picture
                segments += 1
                if segments > MAX_SEGMENTS:
                    return True
                if code == 0xD8:
                    continue  # no length
                if pos + 2 > end:
                    return False
                length = int.from_bytes(mm[pos : pos + 2], "big")
                pos += max(length, 2)
                if code == 0xDA:
                    scans += 1
                    if scans > limit:
                        return True
    return False


def pixels_allowed(format_: str, width: int, height: int) -> bool:
    """Whether a picture of this format and size may be decoded. Decided from the header."""
    return 0 < width * height <= MAX_PIXELS_BY_FORMAT.get(format_, 0)


class _Guard:
    """The crash markers of the jobs now running. A clean stop puts each back as it was before
    that start, since the process is about to end in the middle of the decode and that is not the
    photo's doing. A job that is still running afterwards leaves its marker alone."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._active: dict[Path, str | None] = {}
        self.big = threading.Lock()  # one large picture that is decoded whole at a time

    def begin(self, marker: Path, value: str) -> bool:
        with self._lock:
            if self._stopped:
                return False
            self._active[marker] = marker.read_text() if marker.exists() else None
            marker.write_text(value)
            return True

    def end(self, marker: Path) -> None:
        with self._lock:
            if self._active.pop(marker, self) is not self:  # still ours: not stopped meanwhile
                marker.unlink(missing_ok=True)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            for marker, before in self._active.items():
                with contextlib.suppress(OSError):  # a full disk must not stop the rest
                    if before is None:
                        marker.unlink(missing_ok=True)
                    else:
                        marker.write_text(before)
            self._active.clear()


def _make_guarded(
    orig: Path, view: Path, thumb: Path, marker: Path, alone: bool, guard: _Guard | None = None
):
    """Runs in a picture thread. A marker file shows a start that never finished. A start beside
    other photos writes "0" and counts for nothing, since any of them might be the deadly one.
    A start with nothing else running adds one, and at CRASH_LIMIT the photo is given up on
    instead of killing every restart. Only a death, not an error, leaves the marker behind. The
    marker is written before the file is opened for any reason, even to see how big it is."""
    guard = guard or _Guard()
    if not orig.exists():
        return _MISSING
    if alone:
        try:
            deaths = int(marker.read_text() or 0)
        except (OSError, ValueError):
            deaths = 0
        if deaths >= CRASH_LIMIT:
            marker.unlink(missing_ok=True)
            return None
        value = str(deaths + 1)
    else:
        value = marker.read_text() if marker.exists() else "0"
    if not guard.begin(marker, value):
        return _STOPPED
    try:
        if _is_big(orig):
            with guard.big:
                made = make_pictures(orig, view, thumb)
        else:
            made = make_pictures(orig, view, thumb)
    except Exception:
        guard.end(marker)
        raise
    guard.end(marker)
    return made


def _is_big(orig: Path) -> bool:
    """A picture that is decoded whole and has many pixels: one of these at a time."""
    try:
        with Image.open(orig, formats=FORMATS) as src:
            return src.format not in ("JPEG", "MPO") and src.width * src.height > BIG_PIXELS
    except Exception:  # noqa: BLE001 - it will be called unreadable (or retried) by the real job
        return False


RETRY_FIRST_S, RETRY_LAST_S = 30.0, 900.0


class PictureWorker:
    """Makes pictures for stored photos, two at a time, on threads of its own.

    Uploads, health checks and shutdown never wait for it: it has its own two threads, at a lower
    priority, and Pillow lets go of the interpreter lock while decoding, resizing and encoding.
    A photo that may have killed the app is made with nothing else running, and a large picture
    that is decoded whole is made one at a time.
    """

    def __init__(self, db: Database, store: PhotoStore) -> None:
        self._db = db
        self._store = store
        self._pool = ThreadPoolExecutor(
            WORKERS, thread_name_prefix="whatsit-pictures", initializer=_lower_priority
        )
        self._clock = time.monotonic
        self._wake = asyncio.Event()
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._pending: set[str] = set()  # waiting in the queue or being made
        self._failed: dict[str, tuple[float, int, int]] = {}  # not before, failures, generation
        self._guard = _Guard()
        self._room = asyncio.Condition()
        self._running = 0
        self._alone = False
        self._waiting_alone = 0
        self._tasks: list[asyncio.Task[None]] = []
        self.on_ready: list[Callable[[str], Awaitable[None]]] = []
        store.rebuilder = self.remake

    def wake(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        """Continues every photo that is still `stored`, such as after a restart."""
        self._tasks = [asyncio.create_task(self._feed())]
        self._tasks += [asyncio.create_task(self._consume()) for _ in range(WORKERS)]
        self.wake()

    async def stop(self) -> None:
        self._guard.stop()  # first: the process may end before anything below finishes
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _feed(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            rows = await self._db.fetchall(
                "SELECT id, session_id FROM photos WHERE state = 'stored' ORDER BY uploaded_at, id"
            )
            for row in rows:
                if row["id"] in self._pending or self._waiting(row["id"]):
                    continue
                self._pending.add(row["id"])
                self._queue.put_nowait((row["id"], row["session_id"]))

    def _waiting(self, photo_id: str) -> bool:
        failed = self._failed.get(photo_id)
        if failed is None or self._store.generation(photo_id) != failed[2]:
            return False  # a mended photo is a new chance
        return self._clock() < failed[0]

    async def _consume(self) -> None:
        while True:
            photo_id, session_id = await self._queue.get()
            try:
                again = await self._one(photo_id, session_id)
            finally:
                self._pending.discard(photo_id)
            if again:
                self.wake()

    async def _enter(self, alone: bool) -> None:
        async with self._room:
            if alone:
                self._waiting_alone += 1
                try:
                    await self._room.wait_for(lambda: self._running == 0)
                finally:
                    self._waiting_alone -= 1
                self._alone = True
            else:
                await self._room.wait_for(lambda: not self._alone and not self._waiting_alone)
            self._running += 1

    async def _leave(self) -> None:
        async with self._room:
            self._running -= 1
            self._alone = False
            self._room.notify_all()

    async def _one(self, photo_id: str, session_id: str) -> bool:
        """Returns True when the photo has to be looked at again at once."""
        ref = _Ref(photo_id, session_id)
        paths = [self._store.path(ref, kind) for kind in ("orig", "view", "thumb")]
        marker = paths[0].with_suffix(".work")
        generation = self._store.generation(photo_id)
        try:
            loop = asyncio.get_running_loop()
            alone = marker.exists()  # the last start did not finish
            await self._enter(alone)
            try:
                made = await loop.run_in_executor(
                    self._pool, _make_guarded, *paths, marker, alone, self._guard
                )
            finally:
                await asyncio.shield(self._leave())
            if made is _STOPPED:
                return False
            if self._store.generation(photo_id) != generation:
                return True  # the original was replaced meanwhile: this was made from the old one
            self._failed.pop(photo_id, None)
            if made is _MISSING:
                log.warning("photo %s has no original on disk", photo_id)
                return False
            if made is None:
                await self._db.execute(
                    "UPDATE photos SET state = 'unreadable' WHERE id = ? AND state = 'stored'",
                    (photo_id,),
                )
                return False
            width, height = made  # type: ignore[misc]
            found = await self._codes(ref)
            if self._store.generation(photo_id) != generation:
                return True
            await self._db.execute(
                "UPDATE photos SET state = 'ready', width = ?, height = ?, codes = ? "
                "WHERE id = ? AND state = 'stored'",
                (width, height, json.dumps(found), photo_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            self._retry_later(photo_id)
            return False
        for hook in self.on_ready:
            try:
                await hook(photo_id)
            except Exception:
                log.exception("a picture hook failed for photo %s", photo_id)
        return False

    async def remake(self, row: "PhotoRef") -> bool:
        """Make the view and thumbnail again (the cache lost them), with the worker's own threads,
        room, crash marker and limit. True when they were made. A photo that was given up on, or
        that fails, is left alone and does not break the reader."""
        ref = _Ref(row.id, row.session_id)
        state = await self._db.fetchone("SELECT state FROM photos WHERE id = ?", (ref.id,))
        if state is None or state["state"] == "unreadable":
            return False
        paths = [self._store.path(ref, kind) for kind in ("orig", "view", "thumb")]
        marker = paths[0].with_suffix(".work")
        try:
            alone = marker.exists()
            await self._enter(alone)
            try:
                made = await asyncio.get_running_loop().run_in_executor(
                    self._pool, _make_guarded, *paths, marker, alone, self._guard
                )
            finally:
                await asyncio.shield(self._leave())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("could not make pictures again for photo %s", ref.id, exc_info=True)
            return False
        if made is None:  # given up on: not again for this photo
            await self._db.execute(
                "UPDATE photos SET state = 'unreadable' WHERE id = ? AND state = 'ready'",
                (ref.id,),
            )
            return False
        if made is _MISSING or made is _STOPPED:
            return False
        log.warning("pictures of photo %s were missing or damaged; made again", ref.id)
        return True

    async def _codes(self, ref: "_Ref") -> list[dict[str, str]]:
        """The barcodes on the view, on a writer thread. Any trouble means none: the photo is
        ready either way."""
        try:
            data = await self._store.read_picture(ref, "view", rebuild=False)
            if data is None:
                return []
            return [
                {"format": c.format, "text": c.text}
                for c in await self._store.thread(read_codes, data)
            ]
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("barcodes could not be read for photo %s", ref.id, exc_info=False)
            return []

    def _retry_later(self, photo_id: str) -> None:
        """Not the file's fault (a read error, memory, a full disk): stay `stored`, try later."""
        failures = self._failed.get(photo_id, (0.0, 0, 0))[1] + 1
        delay = min(RETRY_FIRST_S * 2 ** (failures - 1), RETRY_LAST_S)
        self._failed[photo_id] = (
            self._clock() + delay,
            failures,
            self._store.generation(photo_id),
        )
        log.exception("could not make pictures for photo %s; trying again later", photo_id)
        asyncio.get_running_loop().call_later(delay, self.wake)


class _Ref:
    def __init__(self, id: str, session_id: str) -> None:
        self.id = id
        self.session_id = session_id
