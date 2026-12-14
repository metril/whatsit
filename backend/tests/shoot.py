"""Helpers for tests that start sessions and upload photos."""

import asyncio
import hashlib
import json
import uuid

from conftest import connect_other

TAKEN = "2026-12-12T10:00:00Z"


def new_id() -> str:
    return str(uuid.uuid4())


async def start(client, collection, sid=None) -> str:
    sid = sid or new_id()
    r = await client.put(f"/api/v1/sessions/{sid}", json={"collection_id": collection})
    assert r.status_code == 200, r.text
    return sid


async def make_group(client, sid, gid=None, place_id=None, path=()) -> str:
    gid = gid or new_id()
    body = {"place_id": place_id, "place_path": list(path)}
    r = await client.put(f"/api/v1/sessions/{sid}/groups/{gid}", json=body)
    assert r.status_code == 200, r.text
    return gid


async def put_photo(client, sid, gid, data, *, pid=None, seq=1, taken_at=TAKEN, **kw):
    pid = pid or new_id()
    params = {"group": gid, "taken_at": taken_at, "seq": seq}
    r = await client.put(f"/api/v1/sessions/{sid}/photos/{pid}", params=params, content=data, **kw)
    r.pid = pid
    return r


async def shot(client, collection, data, **kw):
    """A fresh session and group with one photo: (session, group, photo id, response)."""
    sid = await start(client, collection)
    gid = await make_group(client, sid)
    r = await put_photo(client, sid, gid, data, **kw)
    return sid, gid, r.pid, r


async def shoot_one(hb, data=None, **kw):
    from pictures import jpeg

    return await shot(hb.client, hb.collection, data or jpeg(), **kw)


async def pictures_done(app, pid, timeout=30.0) -> str:
    """Wait until the photo is no longer waiting for its pictures; returns its state."""
    async with asyncio.timeout(timeout):
        while True:
            row = await app.state.db.fetchone("SELECT state FROM photos WHERE id = ?", (pid,))
            if row["state"] != "stored":
                return row["state"]
            await asyncio.sleep(0.02)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def files(app, suffix=""):
    return sorted(
        p
        for root in (app.state.photos.root, app.state.photos.cache)
        for p in root.rglob("*")
        if p.is_file() and p.name.endswith(suffix) and p.name != ".whatsit-photos"
    )


def parts(app):
    """Unfinished uploads (picture temporaries are named for their picture, not the photo)."""
    return [
        p for p in files(app, ".part") if ".view.jpg." not in p.name and ".thumb.jpg." not in p.name
    ]


async def second_person(hb, key="bea-key-0002"):
    """Someone else who can reach the same collection."""
    client, user = await connect_other(hb, key)
    hb.fake.keys[key].append({"id": hb.collection, "name": "Home"})
    return client, user


async def add_draft(
    db, sid, gid, pid=None, *, name="Hammer", size="", checks=(), box=None, quantity=1, tags=()
) -> str:
    """A draft as the reader leaves it (its AI value is its value), without running the reader."""
    from whatsit.db import utcnow

    did = new_id()
    value = json.dumps(
        {"name": name, "description": "Steel head.", "size": size, "quantity": quantity,
         "tags": list(tags), "notes": ""}
    )  # fmt: skip
    await db.execute(
        "INSERT INTO drafts (id, session_id, group_id, job_id, position, ai_value, value, "
        "photo_id, box, checks, created_at) VALUES (?, ?, ?, NULL, 0, ?, ?, ?, ?, ?, ?)",
        (did, sid, gid, value, value, pid, None if box is None else json.dumps(box),
         json.dumps(list(checks)), utcnow()),
    )  # fmt: skip
    return did
