"""Moving an older install's `<data>/photos` folder onto the separate photos and cache mounts.

Every step can be repeated after a kill. A file is first written whole beside its destination
(copy, flush, rename into place, flush the folder) and only then deleted from the old place, so
at every moment at least one complete copy exists, and a second run finishes what the first began.
"""

import contextlib
import errno
import logging
import os
import secrets
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger(__name__)

_PICTURES = (".view.jpg", ".thumb.jpg")


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy(src: Path, dest: Path) -> None:
    tmp = dest.with_name(f"{dest.name}.{secrets.token_hex(6)}.part")
    try:
        with open(src, "rb") as r, open(tmp, "wb") as w:
            shutil.copyfileobj(r, w, 1 << 20)
            w.flush()
            os.fsync(w.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_dir(dest.parent)


def _durable(path: Path) -> None:
    """The file's bytes and its folder entry are on disk."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _move(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if _same(src, dest):  # the same file under two names: there is nothing to move
            return
        if dest.stat().st_size == src.stat().st_size:  # a finished copy of an earlier run
            _durable(dest)  # an earlier run may have died before it synced
            src.unlink()
            _fsync_dir(src.parent)
        elif src.name.endswith(_PICTURES):
            src.unlink()  # the cache is made again anyway
        else:
            log.warning("%s differs from %s; both are kept", src, dest)
        return
    try:
        os.rename(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy(src, dest)
        src.unlink()
    _fsync_dir(dest.parent)
    _fsync_dir(src.parent)


def migrate_layout(old: Path, photos: Path, cache: Path) -> int:
    """Move originals from `old` to `photos` and pictures to `cache`. Returns files moved."""
    if not old.is_dir():
        return 0
    if _same(old, cache) or _same(photos, cache):
        raise RuntimeError("The pictures folder must not be the photos folder.")
    same = _same(old, photos)
    moved = 0
    for folder in sorted(old.iterdir()):
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir()):
            name = entry.name
            if name.endswith(".part"):
                if not same:
                    entry.unlink(missing_ok=True)  # an unfinished upload
                continue
            if name.endswith(_PICTURES):
                _move(entry, cache / folder.name / name)
            elif not same:
                _move(entry, photos / folder.name / name)  # `.orig` and its `.work` marker
            else:
                continue
            moved += 1
        if not same:
            with contextlib.suppress(OSError):
                folder.rmdir()
    if not same:
        with contextlib.suppress(OSError):
            old.rmdir()
    if moved:
        log.info("moved %d photo file(s) to the photos and cache folders", moved)
    return moved


NOTE = "Photos are kept in /data. Mount a volume at /photos to keep them apart."


class Dirs(NamedTuple):
    photos: Path
    cache: Path
    note: str | None  # for Settings: why photos are not on their own mount


def resolve_dirs(
    data_dir: Path,
    photos: Path | str = "auto",
    cache: Path | str = "auto",
    ismount: Callable[[Path], bool] = os.path.ismount,
) -> Dirs:
    """ "auto" uses /photos and /cache only when something is mounted there, so a forgotten mount
    never sends photos to a volume that is not kept. Otherwise they stay under /data."""
    note = None
    if photos == "auto":
        mounted = ismount(Path("/photos"))
        photos = Path("/photos") if mounted else data_dir / "photos"
        if not mounted:
            note = NOTE
            log.warning("%s Photos stay in %s.", NOTE, photos)
    if cache == "auto":
        cache = Path("/cache") if ismount(Path("/cache")) else data_dir / "cache"
    return Dirs(Path(photos), Path(cache), note)


MARKER = ".whatsit-photos"
MISMATCH = (
    "The photos folder isn't the one whatsit used. "
    "Mount it at /photos again (or at /data/photos) and restart."
)
_SAMPLE = 200


class WrongPhotosFolder(RuntimeError):
    pass


def _marker(root: Path) -> str | None:
    try:
        return (root / MARKER).read_text().strip() or None
    except OSError:
        return None


def _write_marker(root: Path, ident: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _fsync_dir(root.parent)
    tmp = root / f"{MARKER}.{secrets.token_hex(4)}.part"
    try:
        with open(tmp, "w") as f:
            f.write(ident + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, root / MARKER)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_dir(root)


def _holds(root: Path, live: list[tuple[str, str]]) -> bool:
    """Does the folder hold the originals of (a sample of) the photos the database keeps?"""
    sample = live[:_SAMPLE]
    found = sum((root / sid / f"{pid}.orig").exists() for sid, pid in sample)
    return found > 0 and found * 2 >= len(sample)


def _forget(old: Path, ident: str, before: str | None) -> None:
    """The folder it moved from (or was copied from) no longer vouches for anything."""
    if before == ident:
        (old / MARKER).unlink(missing_ok=True)
        _fsync_dir(old)


def check_identity(root: Path, old: Path, known: str | None, live: list[tuple[str, str]]) -> str:
    """The photos folder carries the id the database recorded, or this is a start where nothing
    is lost by writing one (no live photos), or an older install whose folder holds the
    originals. Anything else is the wrong folder: raises before a single file is touched.
    Returns the id, written into the folder."""
    mine = _marker(root)
    before = _marker(old) if not _same(old, root) else None
    if known is not None and mine == known:
        _forget(old, known, before)
        return known
    if known is None:
        if mine is None and live and not _holds(root, live):
            raise WrongPhotosFolder(MISMATCH)
        ident = mine or secrets.token_hex(16)
    else:
        if live and before != known:
            raise WrongPhotosFolder(MISMATCH)
        ident = known
    _write_marker(root, ident)
    _forget(old, ident, before)
    return ident
