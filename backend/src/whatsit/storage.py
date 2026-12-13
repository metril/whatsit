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
from pathlib import Path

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


def _move(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if dest.stat().st_size == src.stat().st_size:  # a finished copy of an earlier run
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
    same = old.resolve() == photos.resolve()
    if old.resolve() == cache.resolve():
        return 0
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
