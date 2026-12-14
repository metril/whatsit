"""Run by test_confirmed_photo_survives_kill: keeps a photo, prints the receipt, then waits."""

import asyncio
import json
import sys
from pathlib import Path

import httpx
from pictures import jpeg

from whatsit import pictures, session
from whatsit.main import create_app
from whatsit.users import LOCAL_ISSUER, upsert_user

IDS = {
    "collection": "00000000-0000-0000-0000-00000000c001",
    "session": "00000000-0000-0000-0000-00000000a001",
    "group": "00000000-0000-0000-0000-00000000b001",
    "photo": "00000000-0000-0000-0000-00000000d001",
}


async def main(data_dir: Path, hang: bool) -> None:
    if hang:
        import time

        pictures.make_pictures = lambda *a: time.sleep(
            600
        )  # the kill lands while pictures are made
    app = create_app(
        data_dir=data_dir,
        photos_dir=data_dir.parent / "photos",
        cache_dir=data_dir.parent / "cache",
        static_dir=None,
    )
    async with app.router.lifespan_context(app):
        db = app.state.db
        user = await upsert_user(db, LOCAL_ISSUER, "kill-test", "Kay", None, False)
        await db.execute(
            "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at) "
            "VALUES (?, ?, 'Home', ?, '2026-12-12T10:00:00.000000Z')",
            (IDS["session"], IDS["collection"], user.id),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
            secret = app.state.settings.get().session_secret
            client.cookies.set(session.COOKIE, session.sign(secret, session.payload(user.id)))
            base = f"/api/v1/sessions/{IDS['session']}"
            r = await client.put(
                f"{base}/groups/{IDS['group']}", json={"place_id": None, "place_path": []}
            )
            assert r.status_code == 200, r.text
            r = await client.put(
                f"{base}/photos/{IDS['photo']}",
                params={"group": IDS["group"], "taken_at": "2026-12-12T10:00:00Z", "seq": 1},
                content=jpeg((400, 300)),
            )
            assert r.status_code == 201, r.text
            print(json.dumps({"receipt": r.json(), "user": user.id}), flush=True)
            await asyncio.sleep(600)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2] == "hang"))
