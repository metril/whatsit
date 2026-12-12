import asyncio
import errno
import json
import os
import signal
import sys
from pathlib import Path

import pytest
from conftest import session_cookie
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


def _raw(app, client, path, params, chunks, length):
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
