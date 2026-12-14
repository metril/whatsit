import asyncio
import errno
import os
from pathlib import Path

import pytest
from shoot import pictures_done, shoot_one

from whatsit import storage
from whatsit.sessions import find_photo
from whatsit.storage import migrate_layout

SID = "00000000-0000-0000-0000-00000000a001"


def old_layout(root, names=("p1", "p2")):
    old = root / "data" / "photos" / SID
    old.mkdir(parents=True)
    for n in names:
        (old / f"{n}.orig").write_bytes(b"orig-" + n.encode())
        (old / f"{n}.view.jpg").write_bytes(b"view-" + n.encode())
        (old / f"{n}.thumb.jpg").write_bytes(b"thumb-" + n.encode())
    (old / "p1.work").write_text("0")
    (old / "p9.abc.part").write_bytes(b"half")
    return root / "data" / "photos"


def check_moved(root, names=("p1", "p2")):
    for n in names:
        assert (root / "photos" / SID / f"{n}.orig").read_bytes() == b"orig-" + n.encode()
        assert (root / "cache" / SID / f"{n}.view.jpg").read_bytes() == b"view-" + n.encode()
        assert (root / "cache" / SID / f"{n}.thumb.jpg").read_bytes() == b"thumb-" + n.encode()
    assert (root / "photos" / SID / "p1.work").exists()
    assert not (root / "data" / "photos").exists()
    assert not list(root.rglob("*.part"))


def test_migrate_on_one_filesystem(tmp_path):
    old = old_layout(tmp_path)
    migrate_layout(old, tmp_path / "photos", tmp_path / "cache")
    check_moved(tmp_path)


def test_migrate_across_filesystems_copies_then_deletes(tmp_path, monkeypatch):
    old = old_layout(tmp_path)

    def exdev(a, b):
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(storage.os, "rename", exdev)
    migrate_layout(old, tmp_path / "photos", tmp_path / "cache")
    check_moved(tmp_path)


def test_a_crash_mid_move_loses_nothing_and_resumes(tmp_path, monkeypatch):
    old = old_layout(tmp_path)
    monkeypatch.setattr(storage.os, "rename", lambda a, b: (_ for _ in ()).throw(
        OSError(errno.EXDEV, "x")))  # fmt: skip
    real_unlink = storage.Path.unlink
    seen = []

    def dying(self, *a, **k):
        if self.name.endswith(".orig") and not seen and self.parent == old / SID:
            seen.append(self)
            raise KeyboardInterrupt  # killed after the copy, before the old file goes
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(storage.Path, "unlink", dying)
    with pytest.raises(KeyboardInterrupt):
        migrate_layout(old, tmp_path / "photos", tmp_path / "cache")
    assert seen and seen[0].exists()  # the old copy is still there
    assert (tmp_path / "photos" / SID / seen[0].name).exists()  # and so is the new one
    monkeypatch.undo()
    migrate_layout(old, tmp_path / "photos", tmp_path / "cache")
    check_moved(tmp_path)
    migrate_layout(old, tmp_path / "photos", tmp_path / "cache")  # idempotent


def test_nothing_to_migrate(tmp_path):
    assert (
        migrate_layout(tmp_path / "data" / "photos", tmp_path / "photos", tmp_path / "cache") == 0
    )
    assert not (tmp_path / "photos").exists()


def test_photos_mounted_over_the_old_folder_keeps_originals(tmp_path):
    old = old_layout(tmp_path)
    migrate_layout(old, old, tmp_path / "cache")
    for n in ("p1", "p2"):
        assert (old / SID / f"{n}.orig").read_bytes() == b"orig-" + n.encode()
        assert (tmp_path / "cache" / SID / f"{n}.view.jpg").exists()
        assert not (old / SID / f"{n}.view.jpg").exists()
    assert (old / SID / "p9.abc.part").exists()  # left for the normal start-up sweep


async def test_start_up_migrates_an_old_install(make_client, data_dir):
    old = old_layout(data_dir.parent)
    assert old == data_dir / "photos"
    await make_client()
    assert (data_dir.parent / "photos" / SID / "p1.orig").exists()
    assert not (data_dir / "photos").exists()


async def test_purge_covers_both_roots(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    store = hb.app.state.photos
    row = await find_photo(hb.app.state.db, pid)
    paths = [store.path(row, k) for k in ("orig", "view", "thumb")]
    assert all(p.exists() for p in paths)
    assert paths[0].parent.parent != paths[1].parent.parent
    assert await store.purge([row]) == 1
    assert not any(p.exists() for p in paths)


async def test_the_sweep_removes_cache_with_no_original(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    store = hb.app.state.photos
    stray = store.cache / "00000000-0000-0000-0000-0000000000ff"
    stray.mkdir()
    (stray / "x.view.jpg").write_bytes(b"x")
    row = await find_photo(hb.app.state.db, pid)
    await store.purge([row])
    await store.finish_purges()  # the leftover sweep
    assert not stray.exists() and not (store.cache / sid).exists()


# -- aliases of the same folder never lose an original -----------------------------------------


def test_a_photos_folder_that_is_an_alias_of_the_old_one_loses_nothing(tmp_path):
    old = old_layout(tmp_path)
    alias = tmp_path / "mount"
    alias.symlink_to(old, target_is_directory=True)  # what a bind mount looks like to samefile
    migrate_layout(old, alias, tmp_path / "cache")
    for n in ("p1", "p2"):
        assert (old / SID / f"{n}.orig").read_bytes() == b"orig-" + n.encode()


def test_a_session_folder_that_is_an_alias_loses_nothing(tmp_path):
    old = old_layout(tmp_path)
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / SID).symlink_to(old / SID, target_is_directory=True)
    migrate_layout(old, photos, tmp_path / "cache")
    for n in ("p1", "p2"):
        assert (old / SID / f"{n}.orig").read_bytes() == b"orig-" + n.encode()


def test_the_old_file_goes_only_after_the_new_copy_is_durable(tmp_path, monkeypatch):
    old = old_layout(tmp_path, names=("p1",))
    new = tmp_path / "photos" / SID
    new.mkdir(parents=True)
    (new / "p1.orig").write_bytes(b"orig-p1")  # a copy a killed run left, maybe not yet synced
    events = []
    real_fsync, real_unlink = os.fsync, storage.Path.unlink

    def fsync(fd):
        events.append(("fsync", os.readlink(f"/proc/self/fd/{fd}")))
        return real_fsync(fd)

    def unlink(self, *a, **k):
        events.append(("unlink", str(self)))
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(storage.os, "fsync", fsync)
    monkeypatch.setattr(storage.Path, "unlink", unlink)
    migrate_layout(old, tmp_path / "photos", tmp_path / "cache")
    gone = events.index(("unlink", str(old / SID / "p1.orig")))
    before = [e for e in events[:gone] if e[0] == "fsync"]
    assert ("fsync", str(new / "p1.orig")) in before and ("fsync", str(new)) in before


def test_the_cache_may_not_be_the_old_folder(tmp_path):
    old = old_layout(tmp_path)
    with pytest.raises(RuntimeError):
        migrate_layout(old, tmp_path / "photos", old)


# -- which folders are used --------------------------------------------------------------------


def test_auto_uses_the_mounts_only_when_they_are_mounted(tmp_path):
    data = tmp_path / "data"
    mounted = storage.resolve_dirs(data, "auto", "auto", ismount=lambda p: True)
    assert (mounted.photos, mounted.cache) == (Path("/photos"), Path("/cache"))
    assert mounted.note is None
    bare = storage.resolve_dirs(data, "auto", "auto", ismount=lambda p: False)
    assert (bare.photos, bare.cache) == (data / "photos", data / "cache")
    assert bare.note == ("Photos are kept in /data. Mount a volume at /photos to keep them apart.")


def test_explicit_folders_are_taken_as_given(tmp_path):
    got = storage.resolve_dirs(
        tmp_path / "d", tmp_path / "p", tmp_path / "c", ismount=lambda p: False
    )
    assert (got.photos, got.cache, got.note) == (tmp_path / "p", tmp_path / "c", None)


async def test_auto_without_mounts_keeps_photos_in_data(tmp_path, monkeypatch):
    from whatsit.main import create_app

    monkeypatch.setattr(storage.os.path, "ismount", lambda p: False)
    app = create_app(data_dir=tmp_path / "d", static_dir=None)
    async with app.router.lifespan_context(app):
        assert app.state.photos.root == tmp_path / "d" / "photos"
        assert app.state.photos.cache == tmp_path / "d" / "cache"
        assert "Mount a volume at /photos" in app.state.storage_note


async def test_a_cache_sweep_keeps_pictures_whose_original_is_missing(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    store = hb.app.state.photos
    row = await find_photo(hb.app.state.db, pid)
    store.path(row, "orig").unlink()  # a mis-mounted /photos: the row is still live
    await store.finish_purges()
    assert store.path(row, "view").exists() and store.path(row, "thumb").exists()


def test_a_jpeg_with_both_markers_and_garbage_inside_is_not_sound():
    from whatsit.photos import _sound

    assert not _sound(b"\xff\xd8" + b"garbage" * 20 + b"\xff\xd9")


# -- the photos folder must be the one whatsit used --------------------------------------------

LIVE = [(SID, "p1"), (SID, "p2")]


def put_originals(root, live=LIVE):
    for sid, pid in live:
        (root / sid).mkdir(parents=True, exist_ok=True)
        (root / sid / f"{pid}.orig").write_bytes(b"x")


def test_a_fresh_install_gets_a_marker(tmp_path):
    root = tmp_path / "photos"
    got = storage.check_identity(root, tmp_path / "old", None, [])
    assert (root / storage.MARKER).read_text().strip() == got


def test_an_old_install_adopts_the_marker_when_it_holds_the_originals(tmp_path):
    root = tmp_path / "photos"
    put_originals(root)
    got = storage.check_identity(root, tmp_path / "old", None, LIVE)
    assert (root / storage.MARKER).read_text().strip() == got


def test_an_empty_folder_is_not_adopted_for_live_photos(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    with pytest.raises(storage.WrongPhotosFolder):
        storage.check_identity(root, tmp_path / "old", None, LIVE)
    assert not (root / storage.MARKER).exists()


def test_the_wrong_folder_is_refused_and_nothing_is_written(tmp_path):
    root = tmp_path / "photos"
    first = storage.check_identity(root, tmp_path / "old", None, [])
    assert storage.check_identity(root, tmp_path / "old", first, LIVE) == first
    elsewhere = tmp_path / "other"
    with pytest.raises(storage.WrongPhotosFolder, match="isn't the one whatsit used"):
        storage.check_identity(elsewhere, tmp_path / "old", first, LIVE)
    assert not elsewhere.exists()
    assert storage.check_identity(elsewhere, tmp_path / "old", first, []) == first  # no photos


def test_the_marker_of_the_old_folder_carries_over_and_goes(tmp_path):
    old, root = tmp_path / "data" / "photos", tmp_path / "photos"
    first = storage.check_identity(old, tmp_path / "x", None, [])
    put_originals(root)
    assert storage.check_identity(root, old, first, LIVE) == first
    assert (root / storage.MARKER).read_text().strip() == first
    assert not (old / storage.MARKER).exists()


async def test_a_removed_mount_stops_the_start_and_a_returned_one_starts(hb):
    from whatsit.main import create_app

    state = hb.app.state
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    assert state.settings.get().photos_id
    before = sorted(p for p in state.photos.root.rglob("*"))
    gone = state.data_dir.parent / "gone"
    app = create_app(
        data_dir=state.data_dir, photos_dir=gone, cache_dir=state.cache_dir, static_dir=None
    )
    with pytest.raises(storage.WrongPhotosFolder):
        async with app.router.lifespan_context(app):
            pass
    assert sorted(state.photos.root.rglob("*")) == before and not gone.exists()
    assert any(state.cache_dir.rglob("*.view.jpg"))
    app = create_app(
        data_dir=state.data_dir,
        photos_dir=state.photos_dir,
        cache_dir=state.cache_dir,
        static_dir=None,
    )
    async with app.router.lifespan_context(app):
        pass


async def test_the_process_exits_non_zero_on_the_wrong_folder(hb, tmp_path):
    import subprocess
    import sys

    state = hb.app.state
    await shoot_one(hb)
    run = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "whatsit.cli", "serve", "--data-dir", str(state.data_dir),
         "--photos-dir", str(tmp_path / "gone"), "--cache-dir", str(state.cache_dir),
         "--host", "127.0.0.1", "--port", "0"],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert run.returncode != 0
    assert "The photos folder isn't the one whatsit used." in run.stderr


async def test_an_upgrade_with_no_new_mounts_moves_only_the_pictures(hb, monkeypatch):
    from whatsit.main import create_app

    state = hb.app.state
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    row = await find_photo(state.db, pid)
    legacy = state.data_dir / "photos" / sid
    legacy.mkdir(parents=True)
    for kind in ("orig", "view", "thumb"):  # the layout before the split
        src = state.photos.path(row, kind)
        (legacy / src.name).write_bytes(src.read_bytes())
    await state.settings.update_internal({"photos_id": None})  # nothing was ever recorded
    monkeypatch.setattr(storage.os.path, "ismount", lambda p: False)
    made = []
    from whatsit import pictures

    real = pictures.make_pictures
    monkeypatch.setattr(pictures, "make_pictures", lambda *a: made.append(a) or real(*a))
    app = create_app(data_dir=state.data_dir, static_dir=None)
    async with app.router.lifespan_context(app):
        assert sorted(p.name for p in (state.data_dir / "photos" / sid).iterdir()) == [
            f"{pid}.orig"
        ]
        assert (state.data_dir / "cache" / sid / f"{pid}.view.jpg").exists()
        assert (state.data_dir / "cache" / sid / f"{pid}.thumb.jpg").exists()
        assert await app.state.photos.read_picture(row, "view")
    assert made == []


async def test_a_copied_marker_in_the_old_folder_never_vouches_again(hb):
    from whatsit.main import create_app

    state = hb.app.state
    await shoot_one(hb)
    old = state.data_dir / "photos"
    old.mkdir()
    (old / storage.MARKER).write_text((state.photos.root / storage.MARKER).read_text())
    app = create_app(
        data_dir=state.data_dir,
        photos_dir=state.photos_dir,
        cache_dir=state.cache_dir,
        static_dir=None,
    )
    async with app.router.lifespan_context(app):
        pass
    assert not (old / storage.MARKER).exists()
    gone = create_app(
        data_dir=state.data_dir,
        photos_dir=state.data_dir.parent / "gone",
        cache_dir=state.cache_dir,
        static_dir=None,
    )
    with pytest.raises(storage.WrongPhotosFolder):
        async with gone.router.lifespan_context(gone):
            pass
