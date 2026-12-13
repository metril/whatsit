import asyncio
import errno
import json
import os
import signal
import sys
from pathlib import Path

import pytest
from conftest import layout, session_cookie
from kill_child import IDS
from pictures import jpeg
from shoot import (
    files,
    make_group,
    new_id,
    parts,
    pictures_done,
    put_photo,
    sha,
    shoot_one,
    start,
)

from whatsit import photos as photos_module
from whatsit.photos import MAX_BYTES
from whatsit.sessions import find_photo

HERE = Path(__file__).parent


def _full(*_a):
    raise OSError(errno.ENOSPC, "No space left on device")


async def _row(app, pid):
    return await find_photo(app.state.db, pid)


async def test_confirmed_photo_survives_kill(make_client, data_dir):
    data = jpeg((400, 300))
    for mode in ("hang", "run"):  # killed while pictures are made, then killed again after
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(HERE / "kill_child.py"), str(data_dir), mode,
            stdout=asyncio.subprocess.PIPE,
        )  # fmt: skip
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), 60)
            out = json.loads(line)
        finally:
            proc.send_signal(signal.SIGKILL)  # no goodbye: a power cut as far as the app can tell
            await proc.wait()
        assert out["receipt"]["sha256"] == sha(data)
        if mode == "hang":
            break
    app, client = await make_client()  # a fresh app on the same folder
    row = await _row(app, IDS["photo"])
    assert row.sha256 == out["receipt"]["sha256"] == sha(data)
    assert app.state.photos.path(row, "orig").read_bytes() == data
    assert await pictures_done(app, IDS["photo"]) == "ready"
    await app.state.db.execute(
        "INSERT INTO memberships (user_id, collection_id, name, checked_at) "
        "VALUES (?, ?, 'Home', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))",
        (out["user"], IDS["collection"]),
    )
    client.cookies.set("whatsit_session", session_cookie(app, out["user"]))
    r = await client.get(f"/api/v1/photos/{IDS['photo']}/image")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
    assert parts(app) == []


async def test_no_receipt_before_commit(hb, monkeypatch):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    data, pid = jpeg(), new_id()
    real = hb.app.state.db.execute
    failures = []

    async def failing(sql, params=()):
        if sql.startswith("INSERT INTO photos") and not failures:
            failures.append(1)
            raise RuntimeError("the database could not commit")
        return await real(sql, params)

    monkeypatch.setattr(hb.app.state.db, "execute", failing)
    r = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert r.status_code == 500 and "sha256" not in r.text
    assert await _row(hb.app, pid) is None
    r = await put_photo(hb.client, sid, gid, data, pid=pid)  # the phone still has it and retries
    assert r.status_code == 201 and r.json()["sha256"] == sha(data)
    assert parts(hb.app) == []


async def test_same_photo_twice_is_one_photo(hb):
    sid, gid, pid, first = await shoot_one(hb)
    data = jpeg()
    assert first.status_code == 201
    again = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert again.status_code == 200 and again.json() == first.json()
    count = await hb.app.state.db.fetchone("SELECT COUNT(*) AS n FROM photos")
    assert count["n"] == 1
    assert first.json() == {"id": pid, "sha256": sha(data), "bytes": len(data)}


async def test_same_id_other_bytes_is_409_and_keeps_first(hb):
    sid, gid, pid, first = await shoot_one(hb)
    row = await _row(hb.app, pid)
    orig = hb.app.state.photos.path(row, "orig")
    r = await put_photo(hb.client, sid, gid, jpeg((10, 10)), pid=pid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "photo_conflict"
    assert sha(orig.read_bytes()) == first.json()["sha256"]
    assert (await _row(hb.app, pid)).sha256 == first.json()["sha256"]
    assert parts(hb.app) == []


@pytest.mark.parametrize("same", [True, False])
async def test_two_uploads_at_once_make_one_row(hb, same):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    pid = new_id()
    a, b = jpeg((200, 100)), jpeg((200, 100)) if same else jpeg((100, 50))
    results = await asyncio.gather(
        put_photo(hb.client, sid, gid, a, pid=pid), put_photo(hb.client, sid, gid, b, pid=pid)
    )
    codes = sorted(r.status_code for r in results)
    assert codes == ([200, 201] if same else [201, 409])
    count = await hb.app.state.db.fetchone("SELECT COUNT(*) AS n FROM photos")
    assert count["n"] == 1
    row = await _row(hb.app, pid)
    winner = next(r for r in results if r.status_code == 201)
    assert row.sha256 == winner.json()["sha256"]
    assert sha(hb.app.state.photos.path(row, "orig").read_bytes()) == row.sha256
    assert parts(hb.app) == []


def _raw(app, client, path, params, chunks, length, stall=False):
    """Drive the app below HTTP: body chunks, then the client goes away."""
    cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT",
        "scheme": "https", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": "&".join(f"{k}={v}" for k, v in params.items()).encode(),
        "headers": [(b"cookie", cookie.encode()), (b"content-length", str(length).encode())],
        "client": ("127.0.0.1", 1), "server": ("test", 443),
    }  # fmt: skip
    events = [{"type": "http.request", "body": c, "more_body": True} for c in chunks]
    sent = []

    async def receive():
        if events:
            return events.pop(0)
        if stall:
            await asyncio.Event().wait()  # the phone says nothing and does not hang up
        await asyncio.sleep(0)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    return app(scope, receive, send), sent


async def test_cut_off_upload_is_not_kept(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    pid = new_id()
    params = {"group": gid, "taken_at": "2026-12-12T10:00:00Z", "seq": 1}
    run, sent = _raw(
        hb.app, hb.client, f"/api/v1/sessions/{sid}/photos/{pid}", params,
        [b"x" * 1_500_000, b"y" * 1_500_000], 9_000_000,
    )  # fmt: skip
    await run
    assert await _row(hb.app, pid) is None
    assert files(hb.app) == []  # no part file, no original
    retry = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert retry.status_code == 201


async def test_a_body_shorter_than_content_length_is_refused(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    request = hb.client.build_request(
        "PUT",
        f"/api/v1/sessions/{sid}/photos/{new_id()}",
        params={"group": gid, "taken_at": "2026-12-12T10:00:00Z", "seq": 1},
        content=jpeg(),
    )
    request.headers["content-length"] = str(len(jpeg()) + 100)
    # httpx's own transport would refuse a mismatch, so say it to the app directly
    cookie = "; ".join(f"{k}={v}" for k, v in hb.client.cookies.items())
    body = jpeg()
    sent = []
    done = []

    async def receive():
        if not done:
            done.append(1)
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT",
        "scheme": "https", "path": request.url.path, "raw_path": request.url.path.encode(),
        "root_path": "", "query_string": request.url.query,
        "headers": [
            (b"cookie", cookie.encode()),
            (b"content-length", str(len(body) + 100).encode()),
        ],
        "client": ("127.0.0.1", 1), "server": ("test", 443),
    }  # fmt: skip
    await hb.app(scope, receive, send)
    assert sent[0]["status"] == 400
    assert files(hb.app) == []


async def test_a_cancelled_request_still_leaves_a_consistent_photo(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    data, pid = jpeg(), new_id()
    real = hb.app.state.db.execute
    reached, release = asyncio.Event(), asyncio.Event()

    async def slow(sql, params=()):
        if sql.startswith("INSERT INTO photos"):
            reached.set()
            await release.wait()
        return await real(sql, params)

    hb.app.state.db.execute = slow
    try:
        task = asyncio.ensure_future(put_photo(hb.client, sid, gid, data, pid=pid))
        await reached.wait()
        task.cancel()  # the connection goes while the row is being committed
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.gather(*hb.app.state.photos._settling)  # the commit already under way
    finally:
        hb.app.state.db.execute = real
    row = await _row(hb.app, pid)
    assert row is not None and row.sha256 == sha(data)
    assert hb.app.state.photos.path(row, "orig").read_bytes() == data
    retry = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert retry.status_code == 200 and retry.json()["sha256"] == sha(data)


async def test_server_disk_full_keeps_photo_on_phone(hb, monkeypatch):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    data, pid = jpeg(), new_id()
    with monkeypatch.context() as m:
        m.setattr(photos_module._Sink, "write", _full)
        r = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert r.status_code == 507 and r.json()["error"]["code"] == "server_full"
    assert r.json()["error"]["message"] == (
        "The whatsit server is out of space. Your photos are safe on this phone."
    )
    assert "sha256" not in r.text
    assert await _row(hb.app, pid) is None
    assert files(hb.app) == []
    with monkeypatch.context() as m:  # the flush at the end can run out of room too
        m.setattr(photos_module._Sink, "finish", _full)
        assert (await put_photo(hb.client, sid, gid, data, pid=pid)).status_code == 507
    assert files(hb.app) == []
    r = await put_photo(hb.client, sid, gid, data, pid=pid)  # there is room again
    assert r.status_code == 201 and r.json()["sha256"] == sha(data)


async def test_full_database_is_also_507(hb, monkeypatch):
    import sqlite3

    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    real = hb.app.state.db.execute

    async def full(sql, params=()):
        if sql.startswith("INSERT INTO photos"):
            raise sqlite3.OperationalError("database or disk is full")
        return await real(sql, params)

    monkeypatch.setattr(hb.app.state.db, "execute", full)
    r = await put_photo(hb.client, sid, gid, jpeg())
    assert r.status_code == 507 and r.json()["error"]["code"] == "server_full"


async def test_over_50_mb_is_413(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    big = b"\0" * (MAX_BYTES + 1)
    r = await put_photo(hb.client, sid, gid, big)
    assert r.status_code == 413 and r.json()["error"]["code"] == "photo_too_large"

    async def stream():  # no Content-Length: the limit is checked while reading
        for start_at in range(0, len(big), 1 << 20):
            yield big[start_at : start_at + (1 << 20)]

    r = await put_photo(hb.client, sid, gid, stream())
    assert r.status_code == 413
    assert files(hb.app) == []
    exact = await put_photo(hb.client, sid, gid, b"\0" * MAX_BYTES)
    assert exact.status_code == 201  # unreadable as a picture, but kept all the same


async def test_empty_upload_is_refused(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    r = await put_photo(hb.client, sid, gid, b"")
    assert r.status_code == 422 and files(hb.app) == []


async def test_retry_after_delete_stays_deleted(hb):
    sid, gid, pid, first = await shoot_one(hb)
    assert (await hb.client.delete(f"/api/v1/photos/{pid}")).status_code == 204
    again = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert again.status_code == 200 and again.json() == first.json()
    assert (await _row(hb.app, pid)).deleted_at is not None
    assert (await hb.client.get(f"/api/v1/sessions/{sid}")).json()["groups"] == []
    # nothing was removed from disk
    assert hb.app.state.photos.path(await _row(hb.app, pid), "orig").exists()


async def test_restore_brings_it_back(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    await hb.client.delete(f"/api/v1/photos/{pid}")
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 404
    assert (await hb.client.post(f"/api/v1/photos/{pid}/restore")).status_code == 204
    groups = (await hb.client.get(f"/api/v1/sessions/{sid}")).json()["groups"]
    assert [p["id"] for g in groups for p in g["photos"]] == [pid]
    assert (await hb.client.get(f"/api/v1/photos/{pid}/image")).status_code == 200
    assert (await hb.client.post(f"/api/v1/photos/{new_id()}/restore")).status_code == 404


# What a restart finds after a death at each step.


async def test_a_part_file_is_removed_at_start_and_never_counted(hb, make_client):
    sid, gid, pid, _ = await shoot_one(hb)
    folder = hb.app.state.photos.root / sid
    (folder / f"{new_id()}.abc123.part").write_bytes(b"half")
    app2, _ = await make_client()
    assert parts(app2) == []
    assert len(files(app2, ".orig")) == 1


async def test_an_original_without_a_row_does_not_block_the_retry(hb, make_client):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    pid, data = new_id(), jpeg()
    stray = hb.app.state.photos.root / sid / f"{pid}.orig"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"killed between the rename and the commit")  # or damaged bytes
    app2, _ = await make_client()  # a restart does not delete it, nor trust it
    assert stray.exists() and await _row(app2, pid) is None
    r = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert r.status_code == 201 and r.json()["sha256"] == sha(data)
    assert stray.read_bytes() == data  # the receipt is for the bytes that just arrived


async def test_a_row_without_its_file_is_not_called_existing(hb):
    sid, gid, pid, first = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    row = await _row(hb.app, pid)
    orig = hb.app.state.photos.path(row, "orig")
    orig.unlink()
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)  # the phone still has it
    assert r.status_code == 200 and r.json() == first.json()
    assert orig.read_bytes() == jpeg()  # mended from the retry
    assert await pictures_done(hb.app, pid) == "ready"


async def test_a_damaged_file_is_mended_by_a_retry_not_trusted(hb):
    sid, gid, pid, first = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    orig = hb.app.state.photos.path(await _row(hb.app, pid), "orig")
    damaged = bytearray(orig.read_bytes())
    damaged[100] ^= 0xFF  # same size, other bytes
    orig.write_bytes(bytes(damaged))
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert r.status_code == 200
    assert sha(orig.read_bytes()) == first.json()["sha256"]
    # the wrong bytes under a damaged original are still a conflict, never a repair
    orig.write_bytes(b"bad")
    r = await put_photo(hb.client, sid, gid, jpeg((10, 10)), pid=pid)
    assert r.status_code == 409 and orig.read_bytes() == b"bad"


async def test_a_photo_that_keeps_killing_the_app_is_given_up_on(hb, make_client):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    await hb.app.state.pictures.stop()  # nothing is made until the next start
    r = await put_photo(hb.client, sid, gid, jpeg())
    row = await _row(hb.app, r.pid)
    orig = hb.app.state.photos.path(row, "orig")
    orig.with_suffix(".work").write_text("2")  # two starts that never finished
    app2, _ = await make_client()
    assert await pictures_done(app2, r.pid) == "unreadable"
    assert orig.exists() and not orig.with_suffix(".work").exists()


def test_paths_come_only_from_uuids(hb):
    store = hb.app.state.photos
    from whatsit.photos import NewPhoto

    bad = NewPhoto("../../etc/passwd", new_id(), new_id(), 1, "x", 1)
    with pytest.raises(ValueError):
        store.path(bad, "orig")
    bad = NewPhoto(new_id(), "..", new_id(), 1, "x", 1)
    with pytest.raises(ValueError):
        store.path(bad, "orig")


async def test_temporary_files_stay_in_the_photo_folder(hb, monkeypatch):
    seen = []
    real = os.open

    def spy(path, *a, **k):
        seen.append(str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(photos_module.os, "open", spy)
    await shoot_one(hb)
    parts = [p for p in seen if p.endswith(".part")]
    assert parts and all(Path(p).parent.parent == hb.app.state.photos.root for p in parts)


# -- fsync order, and a receipt never sent before the folders are durable ----------------------


def _spy_io(monkeypatch, app, fail=None):
    """What reaches the disk, in order: file, rename, folder, root (the photos folder), commit."""
    events = []
    root = app.state.photos.root
    real_fsync, real_replace = os.fsync, os.replace
    real_execute = app.state.db.execute

    def label(path):
        path = Path(path)
        if path == root:
            return "root"
        if path.parent == root:
            return "folder"
        if ".jpg" in path.name:
            return None  # pictures, made by the worker alongside
        if path.name.endswith((".part", ".orig")):
            return "file"
        return None

    def fsync(fd):
        try:
            name = label(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            name = None
        if name:
            events.append(name)
            if fail and fail == name:
                raise OSError(errno.EIO, "input/output error")
        return real_fsync(fd)

    def replace(src, dst, *a, **k):
        if str(dst).endswith(".orig"):
            events.append("rename")
        return real_replace(src, dst, *a, **k)

    async def execute(sql, params=()):
        if sql.startswith("INSERT INTO photos"):
            events.append("commit")
        return await real_execute(sql, params)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(app.state.db, "execute", execute)
    return events


async def test_file_rename_folder_root_then_commit(hb, monkeypatch):
    events = _spy_io(monkeypatch, hb.app)
    await shoot_one(hb)
    assert events[-5:] == ["file", "rename", "folder", "root", "commit"]


async def test_a_second_photo_into_a_known_folder_still_syncs_the_folders(hb, monkeypatch):
    sid, gid, _, _ = await shoot_one(hb)
    events = _spy_io(monkeypatch, hb.app)
    await put_photo(hb.client, sid, gid, jpeg((50, 50)), seq=2)
    assert events[-5:] == ["file", "rename", "folder", "root", "commit"]


async def test_a_failed_folder_sync_is_repeated_by_the_retry(hb, monkeypatch):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    pid, data = new_id(), jpeg()
    with monkeypatch.context() as m:
        events = _spy_io(m, hb.app, fail="root")
        r = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert r.status_code == 500 and "commit" not in events
    events = _spy_io(monkeypatch, hb.app)
    r = await put_photo(hb.client, sid, gid, data, pid=pid)
    assert r.status_code == 201
    assert events[-5:] == ["file", "rename", "folder", "root", "commit"]


async def test_a_retry_of_a_mended_photo_syncs_before_it_answers(hb, monkeypatch):
    sid, gid, pid, first = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    orig = hb.app.state.photos.path(await _row(hb.app, pid), "orig")
    orig.unlink()
    with monkeypatch.context() as m:
        _spy_io(m, hb.app, fail="folder")  # the mend renames, then its folder sync fails
        r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert r.status_code == 500 and orig.exists()
    events = _spy_io(monkeypatch, hb.app)
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)  # the file is now there
    assert r.status_code == 200 and r.json() == first.json()
    assert events[-3:] == ["file", "folder", "root"]


async def test_a_no_space_error_on_rename_is_507(hb, monkeypatch):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    real = os.replace

    def replace(src, dst, *a, **k):
        if str(dst).endswith(".orig"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, dst, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", replace)
        r = await put_photo(hb.client, sid, gid, jpeg())
    assert r.status_code == 507 and r.json()["error"]["code"] == "server_full"
    assert parts(hb.app) == []


async def test_a_thread_call_finishes_before_a_cancel_is_seen(hb):
    import threading

    store = hb.app.state.photos
    started, release, done = threading.Event(), threading.Event(), []

    def work():
        started.set()
        release.wait(5)
        done.append(1)
        return 1

    task = asyncio.ensure_future(store.thread(work))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # held back until the thread is finished with its file
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done == [1]


async def test_close_waits_for_a_commit_under_way(hb):
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    real = hb.app.state.db.execute
    reached, release = asyncio.Event(), asyncio.Event()

    async def slow(sql, params=()):
        if sql.startswith("INSERT INTO photos"):
            reached.set()
            await release.wait()
        return await real(sql, params)

    hb.app.state.db.execute = slow
    try:
        pid = new_id()
        task = asyncio.ensure_future(put_photo(hb.client, sid, gid, jpeg(), pid=pid))
        await reached.wait()
        task.cancel()
        closing = asyncio.ensure_future(hb.app.state.photos.close())
        await asyncio.sleep(0.1)
        assert not closing.done()  # the shutdown waits for the commit
        release.set()
        await closing
    finally:
        hb.app.state.db.execute = real
    assert await _row(hb.app, pid) is not None


async def test_mending_puts_an_unreadable_photo_back_in_the_queue(hb):
    sid, gid, pid, first = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    await hb.app.state.db.execute("UPDATE photos SET state = 'unreadable' WHERE id = ?", (pid,))
    orig = hb.app.state.photos.path(await _row(hb.app, pid), "orig")
    orig.unlink()
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert r.status_code == 200
    assert await pictures_done(hb.app, pid) == "ready"


async def test_mending_leaves_a_purged_photo_purged(hb):
    sid, gid, pid, _ = await shoot_one(hb)
    await pictures_done(hb.app, pid)
    store = hb.app.state.photos
    row = await _row(hb.app, pid)
    await hb.app.state.db.execute(
        "UPDATE photos SET purged_at = '2026-12-12T10:00:00Z' WHERE id = ?", (pid,)
    )
    orig = store.path(row, "orig")
    part = orig.with_suffix(".part")
    part.write_bytes(b"x")
    new = photos_module.NewPhoto(pid, sid, gid, row.seq, row.taken_at, row.uploaded_by)
    await store._mend(new, part, orig)
    assert (await _row(hb.app, pid)).state == "ready"


async def test_a_photo_mended_while_its_job_runs_is_made_again(hb, monkeypatch):
    import threading

    from whatsit import pictures

    calls, gate, started = [], threading.Event(), threading.Event()

    def slow(orig, view, thumb):
        calls.append(1)
        started.set()
        gate.wait(10)
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", slow)
    sid, gid, pid, first = await shoot_one(hb)
    await asyncio.to_thread(started.wait, 10)
    row = await _row(hb.app, pid)
    hb.app.state.photos.path(row, "orig").unlink()  # the job is working on a file that is gone
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)
    assert r.status_code == 200
    gate.set()
    async with asyncio.timeout(10):
        while len(calls) < 2:
            await asyncio.sleep(0.02)
    assert await pictures_done(hb.app, pid) == "ready"


async def test_a_stalled_upload_times_out_and_leaves_nothing(hb, monkeypatch):
    from whatsit import routes_sessions

    monkeypatch.setattr(routes_sessions, "IDLE_S", 0.2)
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    params = {"group": gid, "taken_at": "2026-12-12T10:00:00Z", "seq": 1}
    run, sent = _raw(
        hb.app,
        hb.client,
        f"/api/v1/sessions/{sid}/photos/{new_id()}",
        params,
        [b"x" * 2000],
        9_000,
        True,
    )
    # after one chunk the phone says nothing more and does not hang up
    async with asyncio.timeout(5):
        await run
    assert sent[0]["status"] == 400
    assert files(hb.app) == []


async def _setup(data_dir, sid, gid) -> str:
    """One user, session and group (kept if they exist); returns the user's cookie."""
    from unittest.mock import AsyncMock, patch

    from conftest import session_cookie

    from whatsit.main import create_app
    from whatsit.pictures import PictureWorker
    from whatsit.users import LOCAL_ISSUER, upsert_user

    app = create_app(**layout(data_dir), static_dir=None)
    # Only the server may work on the photos, so this setup must not make their pictures.
    with patch.object(PictureWorker, "start", AsyncMock()):
        async with app.router.lifespan_context(app):
            user = await upsert_user(app.state.db, LOCAL_ISSUER, "term-test", "Tess", None, False)
            await app.state.db.execute(
                "INSERT OR IGNORE INTO sessions "
                "(id, collection_id, collection_name, created_by, created_at) "
                "VALUES (?, ?, 'Home', ?, '2026-12-12T10:00:00.000000Z')",
                (sid, new_id(), user.id),
            )
            await app.state.db.execute(
                "INSERT OR IGNORE INTO photo_groups "
                "(id, session_id, place_id, place_path, created_at) "
                "VALUES (?, ?, NULL, '[]', '2026-12-12T10:00:00.000000Z')",
                (gid, sid),
            )
            return session_cookie(app, user.id)


async def _server(data_dir, script=None, ids=None, cookie=None):
    """A real server on a free port. `script` runs instead of the `whatsit` command: it must end
    by calling its main(). Give `cookie` when the user, session and group already exist."""
    sid, gid = ids or (new_id(), new_id())
    cookie = cookie or await _setup(data_dir, sid, gid)
    command = ["-m", "whatsit.cli"] if script is None else [str(script)]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, *command, "serve", "--data-dir", str(data_dir),
        "--photos-dir", str(data_dir.parent / "photos"),
        "--cache-dir", str(data_dir.parent / "cache"),
        "--host", "127.0.0.1", "--port", "0",
        stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    port = None
    async with asyncio.timeout(30):
        while port is None:
            line = (await proc.stderr.readline()).decode()
            assert line, "the server stopped"
            if "running on http://" in line:
                port = int(line.split("http://")[1].split()[0].rsplit(":", 1)[1])
    return proc, port, sid, gid, cookie


async def _stops_within(proc, seconds):
    proc.send_signal(signal.SIGTERM)
    try:
        async with asyncio.timeout(seconds):
            await proc.wait()
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return False
    return True


async def test_sigterm_with_a_half_sent_upload_ends_quickly(data_dir):
    # the server's own grace period is 5 s; the test shortens it in code, and still needs the
    # server to use it
    proc, port, sid, gid, cookie = await _server(data_dir, HERE / "short_grace_serve.py")
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            (
                f"PUT /api/v1/sessions/{sid}/photos/{new_id()}?group={gid}"
                f"&taken_at=2026-12-12T10:00:00Z&seq=1 HTTP/1.1\r\nHost: x\r\n"
                f"Cookie: whatsit_session={cookie}\r\nContent-Length: 5000000\r\n\r\n"
            ).encode()
            + b"x" * 1000
        )
        await writer.drain()
        await asyncio.sleep(0.5)  # the app is now waiting for the rest
        assert await _stops_within(proc, 3)
        writer.close()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_sigterm_after_a_browser_was_connected_ends_quickly(data_dir):
    proc, port, *_ = await _server(data_dir)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /api/v1/health HTTP/1.1\r\nHost: x\r\n\r\n")  # kept alive afterwards
        await writer.drain()
        await reader.readuntil(b"}")
        assert await _stops_within(proc, 10)
        writer.close()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_the_marker_is_written_while_pictures_are_made_and_removed_after(hb, monkeypatch):
    from whatsit import pictures

    seen = []

    def watch(orig, view, thumb):
        seen.append(orig.with_suffix(".work").read_text())
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", watch)
    sid, gid, pid, _ = await shoot_one(hb)
    assert await pictures_done(hb.app, pid) == "ready"
    assert seen == ["0"]
    assert (
        not hb.app.state.photos.path(await _row(hb.app, pid), "orig").with_suffix(".work").exists()
    )


class _Died(BaseException):
    """What a crash looks like to the code: nothing after it runs."""


def test_only_deaths_while_alone_count_towards_giving_up(tmp_path, monkeypatch):
    from whatsit import pictures

    orig = tmp_path / "a.orig"
    orig.write_bytes(b"x")
    marker = orig.with_suffix(".work")
    args = (orig, tmp_path / "v", tmp_path / "t", marker)

    def die(*a):
        raise _Died

    monkeypatch.setattr(pictures, "make_pictures", die)
    for _ in range(3):  # many deaths beside other photos
        with pytest.raises(_Died):
            pictures._make_guarded(*args, False)
        assert marker.read_text() == "0"
    for expected in ("1", "2"):  # now made alone
        with pytest.raises(_Died):
            pictures._make_guarded(*args, True)
        assert marker.read_text() == expected
    monkeypatch.setattr(pictures, "make_pictures", lambda *a: (1, 1))
    assert pictures._make_guarded(*args, True) is None  # given up on, not made
    assert not marker.exists()


async def test_a_suspect_photo_is_made_alone_and_a_good_one_is_not_condemned(
    hb, make_client, monkeypatch
):
    import threading
    import time

    from whatsit import pictures

    await hb.app.state.pictures.stop()
    sid = await start(hb.client, hb.collection)
    gid = await make_group(hb.client, sid)
    shots = [await put_photo(hb.client, sid, gid, jpeg((40 + i, 40)), seq=i) for i in range(4)]
    for r in shots[:2]:  # the app died while these were being made
        marker = hb.app.state.photos.path(await _row(hb.app, r.pid), "orig").with_suffix(".work")
        marker.write_text("0")
    lock, running, overlaps = threading.Lock(), set(), []
    suspects = {r.pid for r in shots[:2]}

    def slow(orig, view, thumb):
        pid = orig.name.split(".")[0]
        with lock:
            others = set(running)
            running.add(pid)
        time.sleep(0.15)
        with lock:
            others |= running - {pid}
            running.discard(pid)
        if (pid in suspects and others) or (others & suspects):
            overlaps.append(pid)
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", slow)
    app2, _ = await make_client()
    for r in shots:
        assert await pictures_done(app2, r.pid) == "ready"
    assert overlaps == []


# -- the picture worker and the process ending ---------------------------------------------------


def _state(data_dir, pid):
    import sqlite3

    with sqlite3.connect(data_dir / "whatsit.db") as db:
        row = db.execute("SELECT state FROM photos WHERE id = ?", (pid,)).fetchone()
    return row[0] if row else None


async def test_a_real_sigterm_during_a_decode_puts_the_marker_back(data_dir):
    import httpx

    ids, pid = (new_id(), new_id()), new_id()
    proc, port, sid, gid, cookie = await _server(data_dir, HERE / "slow_serve.py", ids)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            r = await c.put(
                f"/api/v1/sessions/{sid}/photos/{pid}",
                params={"group": gid, "taken_at": "2026-12-12T10:00:00Z", "seq": 1},
                content=jpeg(),
                headers={"cookie": f"whatsit_session={cookie}"},
            )
            assert r.status_code == 201
        async with asyncio.timeout(60):
            while not (data_dir / f"started.{proc.pid}").exists():  # the decode has started
                await asyncio.sleep(0.02)
        assert (data_dir.parent / "photos" / sid / f"{pid}.work").read_text() == "0"
        assert await _stops_within(proc, 20)  # the process ends in the middle of the decode
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    assert not (data_dir.parent / "photos" / sid / f"{pid}.work").exists()  # as before the start
    assert _state(data_dir, pid) == "stored"


async def test_clean_restarts_during_a_decode_do_not_condemn_the_photo(
    hb, make_client, monkeypatch
):
    import threading

    from whatsit import pictures

    started, gate = [], threading.Event()

    def slow(*_):
        started.append(1)
        gate.wait(30)
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", slow)
    sid, gid, pid, _ = await shoot_one(hb)
    app = hb.app
    for round_ in range(3):  # a deploy, a restart, a restart: each ends while the decode runs
        async with asyncio.timeout(10):
            while len(started) <= round_:
                await asyncio.sleep(0.01)
        await app.state.pictures.stop()
        if round_ < 2:
            app, _ = await make_client()
    assert await _row(hb.app, pid) is not None and _state(hb.app.state.data_dir, pid) == "stored"
    gate.set()  # the old threads finish late and must leave their markers alone
    monkeypatch.undo()
    app, _ = await make_client()  # now the real decode
    assert await pictures_done(app, pid) == "ready"


def test_a_clean_stop_puts_the_markers_back_and_a_late_thread_leaves_them_alone(tmp_path):
    import threading

    from whatsit import pictures

    for before in (None, "1"):
        orig = tmp_path / f"{before}.orig"
        orig.write_bytes(b"x")
        marker = orig.with_suffix(".work")
        if before:
            marker.write_text(before)
        guard = pictures._Guard()
        inside, release = threading.Event(), threading.Event()

        def slow(*a, inside=inside, release=release):
            inside.set()
            release.wait(10)
            return (1, 1)

        real, pictures.make_pictures = pictures.make_pictures, slow
        try:
            work = threading.Thread(
                target=pictures._make_guarded,
                args=(orig, tmp_path / "v", tmp_path / "t", marker, before is not None, guard),
            )
            work.start()
            assert inside.wait(5)
            assert marker.exists()
            guard.stop()
            assert (marker.read_text() if marker.exists() else None) == before
            release.set()
            work.join(5)
            assert (marker.read_text() if marker.exists() else None) == before  # not touched
            late = pictures._make_guarded(
                orig, tmp_path / "v", tmp_path / "t", marker, before is not None, guard
            )
            assert late is pictures._STOPPED
            assert (marker.read_text() if marker.exists() else None) == before
        finally:
            pictures.make_pictures = real


def test_the_marker_is_there_before_the_file_is_opened(tmp_path, monkeypatch):
    from whatsit import pictures

    orig = tmp_path / "a.orig"
    orig.write_bytes(b"x")
    marker = orig.with_suffix(".work")

    def opening(path):
        assert marker.exists()  # a file that kills the process here must leave its mark
        raise _Died

    monkeypatch.setattr(pictures, "_is_big", opening)
    with pytest.raises(_Died):
        pictures._make_guarded(orig, tmp_path / "v", tmp_path / "t", marker, False)
    assert marker.exists()


async def test_a_failure_record_is_cleared_when_the_photo_is_mended(hb, monkeypatch):
    from whatsit import pictures

    calls = []

    def flaky(orig, view, thumb):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EIO, "disk hiccup")
        return (10, 10)

    monkeypatch.setattr(pictures, "make_pictures", flaky)
    sid, gid, pid, _ = await shoot_one(hb)
    async with asyncio.timeout(5):
        while not calls:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)  # now it waits half a minute
    hb.app.state.photos.path(await _row(hb.app, pid), "orig").unlink()
    r = await put_photo(hb.client, sid, gid, jpeg(), pid=pid)  # the phone sends it again
    assert r.status_code == 200
    assert await pictures_done(hb.app, pid, timeout=5) == "ready"


def test_a_full_disk_cannot_stop_the_rest_of_a_clean_stop(tmp_path, monkeypatch):
    from pathlib import Path

    from whatsit import pictures

    guard = pictures._Guard()
    first, second = tmp_path / "1.work", tmp_path / "2.work"
    first.write_text("0")  # was "0" before this start
    second.write_text("0")
    guard._active = {first: "0", second: None}
    real = Path.write_text

    def full(self, *a, **k):
        if self == first:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", full)
    guard.stop()  # does not raise
    assert not second.exists()  # the rest was still put back
