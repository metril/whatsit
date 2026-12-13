"""Original photos on disk, kept so safely that the phone may delete its copy once we answer.

An answer (the receipt) is only sent when the original is fully written, flushed, renamed into
place, its folder flushed, and its row committed with a full sync. A kill or power cut at any
earlier step leaves only things that are harmless and that a retry from the phone fixes:

- a `.part` file: removed at the next start
- a `.orig` without a row: never trusted. A retry writes its own, checked bytes over it
- a row without its file (or with a damaged one): a retry with the same bytes repairs it
"""

import asyncio
import contextlib
import errno
import hashlib
import io
import logging
import os
import secrets
import sqlite3
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

from PIL import Image

from whatsit.db import Database, utcnow
from whatsit.errors import ApiError
from whatsit.schemas import Receipt
from whatsit.sessions import find_photo

log = logging.getLogger(__name__)

MAX_BYTES = 50 * 1024 * 1024
FLUSH_BYTES = 1024 * 1024  # bytes gathered before a trip to a writer thread
_NO_SPACE = (errno.ENOSPC, errno.EDQUOT)

type Kind = Literal["orig", "view", "thumb"]
_SUFFIX = {"orig": ".orig", "view": ".view.jpg", "thumb": ".thumb.jpg"}


class PhotoRef(Protocol):
    id: str
    session_id: str


@dataclass(frozen=True)
class NewPhoto:
    id: str
    session_id: str
    group_id: str
    seq: int
    taken_at: str
    uploaded_by: int
    content_length: int | None = None
    replaces: str | None = None  # a retake: this photo is removed once the new one is kept


def _full(exc: BaseException) -> bool:
    if isinstance(exc, OSError):
        return exc.errno in _NO_SPACE
    return isinstance(exc, sqlite3.OperationalError) and (
        getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL or "disk is full" in str(exc)
    )


def _server_full() -> ApiError:
    return ApiError(
        507,
        "server_full",
        "The whatsit server is out of space. Your photos are safe on this phone.",
    )


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class _Sink:
    """The `.part` file, hashed as it is written. Its methods run on writer threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.digest = hashlib.sha256()
        self.fd: int | None = None

    def open(self) -> None:
        folder = self.path.parent
        if not folder.exists():
            folder.mkdir(parents=True, exist_ok=True)
            _fsync_dir(folder.parent)  # the new folder's own entry must survive a power cut too
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)

    def write(self, data: bytes) -> None:
        assert self.fd is not None
        self.digest.update(data)
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view) :]

    def finish(self) -> None:
        assert self.fd is not None
        os.fsync(self.fd)
        self.close()

    def close(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)


def _hash_file(path: Path) -> tuple[int, str] | None:
    """Size and checksum of what is on disk now, or None if it cannot be read."""
    digest = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as f:
            while chunk := f.read(FLUSH_BYTES):
                digest.update(chunk)
                size += len(chunk)
    except OSError:
        return None
    return size, digest.hexdigest()


def _sync_folders(folder: Path) -> None:
    """The folder's entries, then the entry of the folder itself in the photos folder."""
    _fsync_dir(folder)
    _fsync_dir(folder.parent)


def _install(part: Path, target: Path) -> None:
    os.replace(part, target)  # over a leftover `.orig` that no row vouches for, or a damaged one
    _sync_folders(target.parent)  # every time: an earlier try may have died before its sync


def _checked_and_synced(path: Path, size: int, digest: str) -> bool:
    """Is the file on disk the photo that was confirmed? Then make sure it and its folders are
    durable before saying so: an earlier try may have died between its rename and its sync."""
    if _hash_file(path) != (size, digest):
        return False
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _sync_folders(path.parent)
    return True


class PhotoStore:
    """Originals in `<root>/<session>/<photo>.orig`; the pictures made from them, which can always
    be made again, in `<cache>/<session>/<photo>.view.jpg` and `.thumb.jpg`.

    Temporary files live beside their target, never in /tmp, so a rename stays on one filesystem.
    """

    def __init__(self, db: Database, root: Path, cache: Path | None = None) -> None:
        self._db = db
        self.root = root
        self.cache = cache if cache is not None else root.parent / "cache"
        self._io = ThreadPoolExecutor(4, thread_name_prefix="whatsit-io")
        self._locks: dict[str, list[Any]] = {}  # photo id -> [lock, users]: one writer per photo
        self._settling: set[asyncio.Task[Any]] = set()
        self._mended: dict[str, int] = {}  # photo id -> times its original was replaced

    def generation(self, photo_id: str) -> int:
        """Changes when an original is replaced, so work made from the old one can be dropped."""
        return self._mended.get(photo_id, 0)

    def path(self, row: PhotoRef, kind: Kind) -> Path:
        # Only canonical UUIDs reach a path: anything else raises here.
        base = self.root if kind == "orig" else self.cache
        return base / str(UUID(row.session_id)) / (str(UUID(row.id)) + _SUFFIX[kind])

    async def thread[T](self, fn: Callable[..., T], *args: Any) -> T:
        """Run blocking work on a writer thread. A cancel is held back until the work is done, so
        a file is never closed or renamed under a thread that is still using it."""
        work = asyncio.get_running_loop().run_in_executor(self._io, fn, *args)
        cancelled = False
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break  # the work failed: its error is raised below
        if cancelled:
            if not work.cancelled():
                work.exception()  # seen, so it is not reported as never retrieved
            raise asyncio.CancelledError
        return work.result()

    async def close(self) -> None:
        if self._settling:
            await asyncio.gather(*self._settling, return_exceptions=True)
        self._io.shutdown(wait=False)

    # -- start-up ---------------------------------------------------------------------------

    async def recover(self) -> None:
        """Before the first request: drop unfinished `.part` files, and say what looks wrong."""
        rows = await self._db.fetchall("SELECT id, session_id FROM photos WHERE purged_at IS NULL")
        known = {(r["session_id"], r["id"]) for r in rows}
        try:
            await self.finish_purges()
        except OSError:
            log.warning("could not delete some removed photos' files; trying again later")
        parts, orphans, missing = await self.thread(self._scan, known)
        if parts:
            log.info("removed %d unfinished upload file(s)", parts)
        if orphans:
            log.warning(
                "%d original(s) have no record. They were never confirmed, so the phone "
                "still has them and will send them again",
                orphans,
            )
        if missing:
            log.warning(
                "%d recorded photo(s) have no original on disk. Sending the same photo "
                "again from the phone repairs them",
                missing,
            )

    def _scan(self, known: set[tuple[str, str]]) -> tuple[int, int, int]:
        self.root.mkdir(parents=True, exist_ok=True)
        _fsync_dir(self.root)
        _fsync_dir(self.root.parent)
        parts = orphans = 0
        seen: set[tuple[str, str]] = set()
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue
            for entry in folder.iterdir():
                if entry.name.endswith(".part"):
                    entry.unlink(missing_ok=True)
                    parts += 1
                elif entry.name.endswith(".orig"):
                    key = (folder.name, entry.name.removesuffix(".orig"))
                    seen.add(key)
                    if key not in known:
                        orphans += 1
        self.sweep_cache(parts=True)
        return parts, orphans, len(known - seen)

    def sweep_cache(self, parts: bool = False) -> None:
        """Drop what the cache holds for photos with no original: pictures of removed photos and
        folders left empty (at start-up also unfinished temporaries, which nothing is writing
        yet). Never touches an original."""
        self.cache.mkdir(parents=True, exist_ok=True)
        for folder in self.cache.iterdir():
            if not folder.is_dir():
                continue
            home = self.root / folder.name
            for entry in folder.iterdir():
                name = entry.name
                stem = name.split(".", 1)[0]
                if (parts and name.endswith(".part")) or not (home / f"{stem}.orig").exists():
                    entry.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                folder.rmdir()  # only when empty

    # -- keeping a photo --------------------------------------------------------------------

    async def keep(self, row: NewPhoto, body: AsyncIterator[bytes]) -> tuple[Receipt, bool]:
        """Store the original and return (receipt, created). Nothing is answered before the row is
        committed. Created is False when the same bytes were already kept under this id."""
        part = self.root / row.session_id / f"{row.id}.{secrets.token_hex(8)}.part"
        try:
            digest, size = await self._receive(part, row, body)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        # From here the work finishes even if this request is cancelled: it leaves either a kept
        # photo (the phone's retry then gets the same receipt) or nothing the retry cannot redo.
        task = asyncio.ensure_future(self._settle(row, part, digest, size))
        self._settling.add(task)
        task.add_done_callback(self._settling.discard)
        return await asyncio.shield(task)

    async def _receive(
        self, part: Path, row: NewPhoto, body: AsyncIterator[bytes]
    ) -> tuple[str, int]:
        sink = _Sink(part)
        pending = bytearray()
        total = 0
        try:
            await self.thread(sink.open)
            async for chunk in body:
                total += len(chunk)
                if total > MAX_BYTES:
                    raise ApiError(413, "photo_too_large", "That photo is over 50 MB.")
                pending += chunk
                if len(pending) >= FLUSH_BYTES:
                    data = bytes(pending)
                    pending.clear()
                    await self.thread(sink.write, data)
            if pending:
                await self.thread(sink.write, bytes(pending))
            if row.content_length is not None and total != row.content_length:
                raise ApiError(400, "upload_incomplete", "The photo did not arrive in full.")
            if total == 0:
                raise ApiError(422, "empty_photo", "That photo is empty.")
            await self.thread(sink.finish)
        except OSError as exc:
            if _full(exc):
                raise _server_full() from None
            raise
        finally:
            sink.close()  # no writer thread is running: thread() never lets go of a pending one
        return sink.digest.hexdigest(), total

    async def _settle(
        self, row: NewPhoto, part: Path, digest: str, size: int
    ) -> tuple[Receipt, bool]:
        receipt = Receipt(id=row.id, sha256=digest, bytes=size)
        orig = self.path(row, "orig")
        try:
            async with self._lock(row.id):
                have = await find_photo(self._db, row.id)
                if have is not None:
                    if have.session_id != row.session_id:
                        raise ApiError(404, "not_found", "Not found")
                    if (have.sha256, have.bytes) != (digest, size):
                        raise ApiError(
                            409,
                            "photo_conflict",
                            "A different photo was already kept under this id.",
                        )
                    if have.purged_at is not None:  # the same photo, removed on purpose
                        return receipt, False
                    # The row alone proves nothing: look at the file, and mend it from these bytes.
                    if not await self.thread(_checked_and_synced, orig, size, digest):
                        await self._mend(row, part, orig)
                    return receipt, False
                await self.thread(_install, part, orig)
                insert = (
                    "INSERT INTO photos (id, session_id, group_id, sha256, bytes, state, seq, "
                    "taken_at, uploaded_at, uploaded_by) "
                    "VALUES (?, ?, ?, ?, ?, 'stored', ?, ?, ?, ?)",
                    (
                        row.id,
                        row.session_id,
                        row.group_id,
                        digest,
                        size,
                        row.seq,
                        row.taken_at,
                        utcnow(),
                        row.uploaded_by,
                    ),
                )
                if row.replaces is None:
                    await self._db.execute(*insert)
                else:  # the old photo goes in the same commit, so a failure keeps it
                    await self._db.execute_atomic(
                        [
                            insert,
                            (
                                "UPDATE photos SET deleted_at = ? WHERE id = ? AND group_id = ? "
                                "AND deleted_at IS NULL",
                                (utcnow(), row.replaces, row.group_id),
                            ),
                        ]
                    )
                return receipt, True
        except (OSError, sqlite3.OperationalError) as exc:
            if _full(exc):
                raise _server_full() from None
            raise
        finally:
            part.unlink(missing_ok=True)  # already gone once it was renamed into place

    async def _mend(self, row: NewPhoto, part: Path, orig: Path) -> None:
        log.warning("original of photo %s was missing or damaged; replaced from a retry", row.id)
        await self.thread(_install, part, orig)
        # Pictures made from the damaged file are not to be trusted: make them again.
        self._mended[row.id] = self.generation(row.id) + 1
        for kind in ("view", "thumb"):
            await self.thread(self.path(row, kind).unlink, True)
        await self._db.execute(
            "UPDATE photos SET state = 'stored', width = NULL, height = NULL "
            "WHERE id = ? AND purged_at IS NULL",
            (row.id,),
        )

    @asynccontextmanager
    async def _lock(self, photo_id: str) -> AsyncIterator[None]:
        entry = self._locks.setdefault(photo_id, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:
                del self._locks[photo_id]

    async def purge(self, rows: list[PhotoRef], *, guard: str = "") -> int:
        """Mark photos as removed, all together, then delete their files. Marked first, so no row
        promises files that are gone; a kill in between leaves files that `finish_purges` removes
        (at start-up and at every sweep). `guard` is an `AND ...` condition on the photo row,
        checked in the same statement as the mark: files go only for the rows it let through.
        Returns how many were marked."""
        now = utcnow()
        got = await self._db.fetch_atomic(
            [
                (
                    f"UPDATE photos SET purged_at = ? WHERE id = ? AND purged_at IS NULL {guard} "
                    "RETURNING id",
                    (now, r.id),
                )
                for r in rows
            ]
        )
        marked = {row["id"] for rs in got for row in rs}
        await self.finish_purges([r for r in rows if r.id in marked])
        return len(marked)

    async def finish_purges(self, rows: list[PhotoRef] | None = None) -> None:
        """Delete the files of photos already marked as removed."""
        full = rows is None
        if rows is None:
            found = await self._db.fetchall(
                "SELECT id, session_id FROM photos WHERE purged_at IS NOT NULL"
            )
            rows = [_Ref(r["id"], r["session_id"]) for r in found]
        paths = [self.path(r, kind) for r in rows for kind in _SUFFIX]
        await self.thread(_unlink_all, paths)
        if full:
            await self.thread(self.sweep_cache)

    async def read_picture(
        self, row: PhotoRef, kind: Kind, *, rebuild: bool = True
    ) -> bytes | None:
        """The picture, made again from the original when it is missing, empty or torn (the cache
        may lose its latest writes in a crash). None when there is no usable original."""
        path = self.path(row, kind)
        data = await self.thread(_read, path)
        if _sound(data) or not rebuild:
            return data if _sound(data) else None
        async with self._lock(row.id):  # one rebuild per photo: later readers find it made
            data = await self.thread(_read, path)
            if _sound(data):
                return data
            if not await self.thread(self._rebuild, row):
                return None
            data = await self.thread(_read, path)
        return data if _sound(data) else None

    def _rebuild(self, row: PhotoRef) -> bool:
        from whatsit import pictures  # late: pictures needs this module

        orig = self.path(row, "orig")
        if not orig.exists():
            return False
        view, thumb = self.path(row, "view"), self.path(row, "thumb")
        for target in (view, thumb):
            target.parent.mkdir(parents=True, exist_ok=True)
        try:
            made = pictures.make_pictures(orig, view, thumb)
        except OSError:
            log.warning("could not make pictures again for photo %s", row.id, exc_info=True)
            return False
        if made is None:
            return False
        log.warning("pictures of photo %s were missing or damaged; made again", row.id)
        return True


@dataclass(frozen=True)
class _Ref:
    id: str
    session_id: str


def _unlink_all(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _sound(data: bytes | None) -> bool:
    """A whole JPEG: a torn or zero-length file (from a crash) is not, so it is made again."""
    if not data or len(data) < 4 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
        return False
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG",)) as im:
            return im.width > 0 and im.height > 0
    except Exception:  # noqa: BLE001
        return False


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
