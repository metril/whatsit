"""Pictures made from an original: the only images anyone is ever shown.

Everything here is untrusted input. Only photo formats are opened, nothing over 120 megapixels is
decoded, and what comes out is always a fresh JPEG: upright, sRGB, with no EXIF, GPS, colour
profile or comment. The original is never changed.
"""

import asyncio
import contextlib
import io
import logging
import os
import secrets
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pillow_heif
from PIL import (  # noqa: F401 - the plugins for FORMATS, and only those, are loaded
    Image,
    ImageCms,
    ImageOps,
    JpegImagePlugin,
    MpoImagePlugin,
    PngImagePlugin,
    WebPImagePlugin,
)

from whatsit.db import Database
from whatsit.photos import PhotoStore

log = logging.getLogger(__name__)

VIEW_PX, VIEW_QUALITY = 2576, 88
THUMB_PX, THUMB_QUALITY = 480, 80
MAX_PIXELS = 120_000_000
FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")  # photos only (JPEG opens MPO too). No GIF, TIFF, EPS
WORKERS = 2
CRASH_LIMIT = 2  # a photo that was being made at this many process deaths is given up on

pillow_heif.register_heif_opener()
# Pillow warns above this and refuses above twice this; the explicit check below is stricter.
Image.MAX_IMAGE_PIXELS = 2 * MAX_PIXELS

_SRGB = ImageCms.createProfile("sRGB")
_WIDE = ("I;16", "I;16L", "I;16B", "I;16N", "I")


def _flatten(im: Image.Image) -> Image.Image:
    """Down to 8 bits and no transparency, so what is left is L, RGB or CMYK."""
    if im.mode in _WIDE:
        return im.point(lambda v: v * (1 / 256)).convert("L")
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        page = Image.new("RGB", rgba.size, (255, 255, 255))
        page.paste(rgba, mask=rgba.getchannel("A"))
        return page
    if im.mode in ("1", "P"):
        return im.convert("L" if im.mode == "1" else "RGB")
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
        with open(tmp, "wb") as f:
            im.save(f, "JPEG", quality=quality, optimize=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def make_pictures(orig: Path, view: Path, thumb: Path) -> tuple[int, int] | None:
    """Make the view and thumbnail. Returns the view's size, or None if the file cannot be opened.

    Problems with the file itself give None. Problems writing (a full disk) are raised.
    """
    try:
        with Image.open(orig, formats=FORMATS) as src:
            if src.width < 1 or src.height < 1 or src.width * src.height > MAX_PIXELS:
                return None
            icc = src.info.get("icc_profile")
            # JPEG only: decode at a smaller scale when the photo is much bigger than the view.
            ratio = VIEW_PX / max(src.size)
            src.draft(None, (round(src.width * ratio), round(src.height * ratio)))
            src.load()
            im = ImageOps.exif_transpose(src)
        im = _flatten(im)
        im.thumbnail((VIEW_PX, VIEW_PX), Image.Resampling.LANCZOS, reducing_gap=3.0)
        im = _srgb(im, icc)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - any trouble with the file means "cannot be opened"
        return None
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


def _make_guarded(orig: Path, view: Path, thumb: Path, marker: Path):
    """Runs in a picture thread. A marker file counts starts that never finished: a file that
    kills the process while being decoded is given up on instead of killing every restart."""
    if not orig.exists():
        return _MISSING
    try:
        tries = int(marker.read_text() or 0)
    except (OSError, ValueError):
        tries = 0
    if tries >= CRASH_LIMIT:
        marker.unlink(missing_ok=True)
        return None
    marker.write_text(str(tries + 1))
    try:
        return make_pictures(orig, view, thumb)
    finally:
        marker.unlink(missing_ok=True)


class PictureWorker:
    """Makes pictures for stored photos, two at a time, on threads of its own.

    Uploads, health checks and shutdown never wait for it: it has its own two threads, at a lower
    priority, and Pillow lets go of the interpreter lock while decoding, resizing and encoding.
    """

    def __init__(self, db: Database, store: PhotoStore) -> None:
        self._db = db
        self._store = store
        self._pool = ThreadPoolExecutor(
            WORKERS, thread_name_prefix="whatsit-pictures", initializer=_lower_priority
        )
        self._wake = asyncio.Event()
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._pending: set[str] = set()  # waiting in the queue or being made
        self._tasks: list[asyncio.Task[None]] = []
        self.on_ready: list[Callable[[str], Awaitable[None]]] = []

    def wake(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        """Continues every photo that is still `stored`, such as after a restart."""
        self._tasks = [asyncio.create_task(self._feed())]
        self._tasks += [asyncio.create_task(self._consume()) for _ in range(WORKERS)]
        self.wake()

    async def stop(self) -> None:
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
                if row["id"] not in self._pending:
                    self._pending.add(row["id"])
                    self._queue.put_nowait((row["id"], row["session_id"]))

    async def _consume(self) -> None:
        while True:
            photo_id, session_id = await self._queue.get()
            try:
                await self._one(photo_id, session_id)
            finally:
                self._pending.discard(photo_id)

    async def _one(self, photo_id: str, session_id: str) -> None:
        ref = _Ref(photo_id, session_id)
        paths = [self._store.path(ref, kind) for kind in ("orig", "view", "thumb")]
        marker = paths[0].with_suffix(".work")
        try:
            loop = asyncio.get_running_loop()
            made = await loop.run_in_executor(self._pool, _make_guarded, *paths, marker)
            if made is _MISSING:
                log.warning("photo %s has no original on disk", photo_id)
                return
            if made is None:
                await self._db.execute(
                    "UPDATE photos SET state = 'unreadable' WHERE id = ? AND state = 'stored'",
                    (photo_id,),
                )
                return
            width, height = made  # type: ignore[misc]
            await self._db.execute(
                "UPDATE photos SET state = 'ready', width = ?, height = ? "
                "WHERE id = ? AND state = 'stored'",
                (width, height, photo_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("could not make pictures for photo %s", photo_id)
            return
        for hook in self.on_ready:
            try:
                await hook(photo_id)
            except Exception:
                log.exception("a picture hook failed for photo %s", photo_id)


class _Ref:
    def __init__(self, id: str, session_id: str) -> None:
        self.id = id
        self.session_id = session_id
