import asyncio
import sqlite3
import subprocess
import sys

import aiosqlite
import pytest

from whatsit import db as db_module
from whatsit.db import Database


async def test_migrations_apply_once(tmp_path):
    path = tmp_path / "t.db"
    db = await Database.open(path)
    await db.execute("INSERT INTO settings (key, value, encrypted) VALUES ('k', 'v', 0)")
    await db.close()
    db = await Database.open(path)  # second open must not re-run or wipe anything
    rows = await db.fetchall("SELECT version FROM schema_migrations")
    assert [r["version"] for r in rows] == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
        17,
    ]
    assert (await db.fetchone("SELECT value FROM settings WHERE key='k'"))["value"] == "v"
    await db.close()


async def test_gap_fill_migration_applies(tmp_path):
    mig = tmp_path / "m"
    mig.mkdir()
    (mig / "0002_b.sql").write_text("CREATE TABLE b (x);")
    db = await Database.open(tmp_path / "t.db", mig)
    await db.close()
    (mig / "0001_a.sql").write_text("CREATE TABLE a (x);")
    db = await Database.open(tmp_path / "t.db", mig)
    assert await db.fetchone("SELECT name FROM sqlite_master WHERE name='a'")
    await db.close()


async def test_duplicate_migration_version_rejected(tmp_path):
    mig = tmp_path / "m"
    mig.mkdir()
    (mig / "0001_a.sql").write_text("CREATE TABLE a (x);")
    (mig / "0001_b.sql").write_text("CREATE TABLE b (x);")
    with pytest.raises(ValueError, match="duplicate migration version 1"):
        await Database.open(tmp_path / "t.db", mig)


@pytest.mark.parametrize("atomic", [True, False])
async def test_cancelled_write_does_not_poison_connection(tmp_path, atomic):
    path = tmp_path / "t.db"
    db = await Database.open(path)
    sql = "INSERT INTO settings (key, value, encrypted) VALUES ('a', 'v', 0)"
    task = asyncio.create_task(db.execute_atomic([(sql, ())]) if atomic else db.execute(sql))
    await asyncio.sleep(0)  # the task is now waiting on the database thread
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await db.execute("INSERT INTO settings (key, value, encrypted) VALUES ('later', 'v', 0)")
    await db.execute_atomic(
        [("INSERT INTO settings (key, value, encrypted) VALUES ('x','v',0)", ())]
    )
    await db.close()
    db = await Database.open(path)
    keys = {r["key"] for r in await db.fetchall("SELECT key FROM settings")}
    assert {"later", "x"} <= keys
    await db.close()


async def test_failing_second_statement_rolls_back_first(tmp_path):
    db = await Database.open(tmp_path / "t.db")
    with pytest.raises(sqlite3.OperationalError):
        await db.execute_atomic(
            [
                ("INSERT INTO settings (key, value, encrypted) VALUES ('a', 'v', 0)", ()),
                ("INSERT INTO nope VALUES (1)", ()),
            ]
        )
    assert await db.fetchone("SELECT 1 FROM settings") is None
    await db.execute("INSERT INTO settings (key, value, encrypted) VALUES ('b', 'v', 0)")
    await db.close()


def test_opening_a_non_database_file_raises_and_exits(tmp_path):
    # A leaked connection keeps its thread alive, so the process would hang at exit.
    path = tmp_path / "bad.db"
    path.write_bytes(b"this is not a sqlite database " * 200)
    code = (
        "import asyncio, sys\n"
        "from whatsit.db import Database\n"
        "try:\n"
        "    asyncio.run(Database.open(sys.argv[1]))\n"
        "except Exception as e:\n"
        "    print(type(e).__name__)\n"
        "    raise SystemExit(3)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 3, result.stderr
    assert "DatabaseError" in result.stdout


async def test_database_from_a_newer_version_is_refused(tmp_path):
    mig = tmp_path / "m"
    mig.mkdir()
    (mig / "0001_a.sql").write_text("CREATE TABLE a (x);")
    (mig / "0002_b.sql").write_text("CREATE TABLE b (x);")
    path = tmp_path / "t.db"
    await (await Database.open(path, mig)).close()
    (mig / "0002_b.sql").unlink()  # an older release opens the newer database
    with pytest.raises(RuntimeError, match="newer version of whatsit") as exc:
        await Database.open(path, mig)
    assert "migration 2" in str(exc.value) and "Downgrading" in str(exc.value)
    # nothing was touched and a matching release still opens it
    (mig / "0002_b.sql").write_text("CREATE TABLE b (x);")
    await (await Database.open(path, mig)).close()


_PARENT = "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);"
_CHILD = (
    "CREATE TABLE notes (id INTEGER PRIMARY KEY, "
    "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE);"
    "INSERT INTO users VALUES (1, 'a'), (2, 'b');"
    "INSERT INTO notes VALUES (1, 1), (2, 2);"
)


def _migrations(tmp_path, *files):
    mig = tmp_path / "m"
    mig.mkdir(exist_ok=True)
    for name, sql in files:
        (mig / name).write_text(sql)
    return mig


async def test_rebuilding_a_parent_table_keeps_children(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    path = tmp_path / "t.db"
    await (await Database.open(path, mig)).close()
    _migrations(
        tmp_path,
        (
            "0002_rebuild.sql",
            "CREATE TABLE users_new (id INTEGER PRIMARY KEY, name TEXT, extra TEXT);"
            "INSERT INTO users_new (id, name) SELECT id, name FROM users;"
            "DROP TABLE users;"
            "ALTER TABLE users_new RENAME TO users;",
        ),
    )
    db = await Database.open(path, mig)
    assert len(await db.fetchall("SELECT * FROM notes")) == 2
    assert await db.fetchone("SELECT extra FROM users")
    await db.close()


async def test_migration_leaving_orphans_is_rolled_back(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    path = tmp_path / "t.db"
    await (await Database.open(path, mig)).close()
    _migrations(tmp_path, ("0002_bad.sql", "CREATE TABLE z (x);DELETE FROM users WHERE id=1;"))
    with pytest.raises(RuntimeError, match="foreign key"):
        await Database.open(path, mig)
    (mig / "0002_bad.sql").unlink()
    db = await Database.open(path, mig)
    assert [r["version"] for r in await db.fetchall("SELECT version FROM schema_migrations")] == [1]
    assert await db.fetchone("SELECT 1 FROM sqlite_master WHERE name='z'") is None
    assert len(await db.fetchall("SELECT * FROM users")) == 2
    await db.close()


async def test_foreign_keys_on_after_migrating(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    db = await Database.open(tmp_path / "t.db", mig)
    assert (await db.fetchone("PRAGMA foreign_keys"))[0] == 1
    await db.close()


@pytest.mark.parametrize("failure", ["orphans", "sql error"])
async def test_foreign_keys_on_after_a_failed_migration(tmp_path, failure):
    sql = (
        "DELETE FROM users WHERE id=1;" if failure == "orphans" else "INSERT INTO nope VALUES (1);"
    )
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD), ("0002_bad.sql", sql))
    conn = await aiosqlite.connect(str(tmp_path / "t.db"), isolation_level=None)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys=ON")
    db = Database(conn)
    with pytest.raises((RuntimeError, sqlite3.OperationalError)):
        await db._migrate(mig)
    assert (await (await conn.execute("PRAGMA foreign_keys")).fetchone())[0] == 1
    await conn.close()


async def _open_raw(tmp_path):
    conn = await aiosqlite.connect(str(tmp_path / "t.db"), isolation_level=None)
    conn.row_factory = aiosqlite.Row
    return conn


async def test_foreign_keys_that_stay_off_stop_startup(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    conn = await _open_raw(tmp_path)
    real = conn.execute

    async def execute(sql, *args):
        # The pragma is silently ignored, as it is inside an open transaction.
        return await real("SELECT 1" if sql == "PRAGMA foreign_keys=ON" else sql, *args)

    conn.execute = execute
    with pytest.raises(RuntimeError, match="could not be switched back on"):
        await Database(conn)._migrate(mig)
    await conn.close()


async def test_cancel_while_foreign_keys_are_switched_back_on(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    conn = await _open_raw(tmp_path)
    real = conn.execute
    pending = asyncio.Event()

    async def execute(sql, *args):
        if sql == "PRAGMA foreign_keys=ON":
            pending.set()
            await asyncio.sleep(0.05)
        return await real(sql, *args)

    conn.execute = execute
    task = asyncio.ensure_future(Database(conn)._migrate(mig))
    await pending.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await (await real("PRAGMA foreign_keys")).fetchone())[0] == 1  # it finished
    await conn.close()


async def test_existing_orphans_stop_a_migration_before_it_starts(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    path = tmp_path / "t.db"
    await (await Database.open(path, mig)).close()
    raw = sqlite3.connect(path)  # damage made outside whatsit
    raw.execute("DELETE FROM users WHERE id=1")
    raw.commit()
    raw.close()
    _migrations(tmp_path, ("0002_c.sql", "CREATE TABLE z (x);"))
    with pytest.raises(RuntimeError, match="already has rows") as exc:
        await Database.open(path, mig)
    message = str(exc.value)
    assert "1 in notes (parent users)" in message and "upgrade 2 was not started" in message
    assert "'a'" not in message and "'b'" not in message  # no row contents


async def test_orphans_from_an_upgrade_are_named_as_its_fault(tmp_path):
    mig = _migrations(tmp_path, ("0001_a.sql", _PARENT + _CHILD))
    path = tmp_path / "t.db"
    await (await Database.open(path, mig)).close()
    _migrations(tmp_path, ("0002_bad.sql", "DELETE FROM users WHERE id=1;"))
    with pytest.raises(RuntimeError, match="upgrade 2 left rows") as exc:
        await Database.open(path, mig)
    assert "1 in notes (parent users)" in str(exc.value)


async def test_synchronous_is_full(tmp_path):
    db = await Database.open(tmp_path / "t.db")
    assert (await db.fetchone("PRAGMA synchronous"))[0] == 2  # FULL
    await db.close()


async def test_cancel_during_rollback_is_not_lost():
    started = asyncio.Event()
    release = asyncio.Event()
    rolled_back = []

    class Conn:
        async def execute(self, sql):
            if sql == "ROLLBACK":
                started.set()
                await release.wait()
                rolled_back.append(True)

    async def work():
        raise ValueError("original")

    task = asyncio.create_task(db_module._transaction(Conn(), work))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()  # still waiting for the rollback to finish
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rolled_back == [True]


async def test_get_user_finds_a_person_by_id(tmp_path):
    from whatsit.users import LOCAL_ISSUER, get_user, upsert_user

    db = await Database.open(tmp_path / "u.db")
    made = await upsert_user(db, LOCAL_ISSUER, "s", "Kay", None, True)
    assert await get_user(db, made.id) == made
    assert await get_user(db, made.id + 1) is None
    await db.close()


async def test_0013_keeps_tidy_items(tmp_path):
    """Upgrading from 0012 with orphan chat ids: tidy rows survive, orphans go NULL, FK is real."""
    from pathlib import Path

    import whatsit

    real = Path(whatsit.__file__).parent / "migrations"
    mig = tmp_path / "m"
    mig.mkdir()
    for p in real.glob("*.sql"):
        if int(p.name[:4]) <= 12:
            (mig / p.name).write_text(p.read_text())
    path = tmp_path / "t.db"
    db = await Database.open(path, mig)
    await db.execute(
        "INSERT INTO users (issuer, subject, name, created_at) VALUES ('i', 's', 'a', 'x')"
    )
    user = await db.fetchone("SELECT id FROM users LIMIT 1")
    uid = user["id"]
    await db.execute(
        "INSERT INTO chats (id, user_id, collection_id, title, created_at, touched_at) "
        "VALUES ('live', ?, 'c', '', 'x', 'x')",
        (uid,),
    )
    for tid, chat in (("t1", "live"), ("t2", "gone"), ("t3", None)):
        await db.execute(
            "INSERT INTO tidies (id, user_id, collection_id, photos, places, created_at, "
            "touched_at, origin, chat_id) VALUES (?, ?, 'c', 0, 0, 'x', 'x', 'chat', ?)",
            (tid, uid, chat),
        )
        await db.execute(
            "INSERT INTO tidy_items (id, tidy_id, user_id, collection_id, item_id, name, "
            "position, state) VALUES (?, ?, ?, 'c', ?, 'n', 0, 'ready')",
            ("i" + tid, tid, uid, "item" + tid),
        )
    await db.close()
    for p in real.glob("*.sql"):
        (mig / p.name).write_text(p.read_text())
    db = await Database.open(path, mig)
    assert len(await db.fetchall("SELECT * FROM tidy_items")) == 3
    got = {r["id"]: r["chat_id"] for r in await db.fetchall("SELECT id, chat_id FROM tidies")}
    assert got == {"t1": "live", "t2": None, "t3": None}
    await db.execute("DELETE FROM chats WHERE id = 'live'")
    assert (await db.fetchone("SELECT chat_id FROM tidies WHERE id = 't1'"))["chat_id"] is None
    assert (await db.fetchone("PRAGMA foreign_keys"))[0] == 1
    assert await db.fetchall("PRAGMA foreign_key_check") == []
    fks = await db.fetchall("PRAGMA foreign_key_list(tidies)")
    assert any(f["from"] == "chat_id" and f["table"] == "chats" and f["on_delete"] == "SET NULL"
               for f in fks)  # fmt: skip
    await db.close()


async def test_0015_keeps_save_steps(tmp_path):
    """Upgrading from 0014: existing save_steps rows survive, and `skipped` is allowed."""
    from pathlib import Path

    import whatsit

    real = Path(whatsit.__file__).parent / "migrations"
    mig = tmp_path / "m"
    mig.mkdir()
    for p in real.glob("*.sql"):
        if int(p.name[:4]) <= 14:
            (mig / p.name).write_text(p.read_text())
    db = await Database.open(tmp_path / "t.db", mig)
    await db.execute(
        "INSERT INTO users (id, issuer, subject, name, created_at) VALUES (1, 'i', 's', 'a', 'x')"
    )
    await db.execute(
        "INSERT INTO sessions (id, collection_id, collection_name, created_by, created_at) "
        "VALUES ('s1', 'c', 'n', 1, 'x')"
    )
    await db.execute(
        "INSERT INTO photo_groups (id, session_id, place_path, created_at) "
        "VALUES ('g1', 's1', '[]', 'x')"
    )
    await db.execute(
        "INSERT INTO drafts (id, session_id, group_id, position, value, created_at) "
        "VALUES ('d1', 's1', 'g1', 0, '{}', 'x')"
    )
    await db.execute(
        "INSERT INTO save_steps (draft_id, step, homebox_id, marker, outcome, attempts, "
        "started_at, finished_at) VALUES ('d1', 'create', 'hb', 'm', 'done', 2, 's', 'f'), "
        "('d1', 'photo:p', NULL, NULL, 'started', 0, NULL, NULL)"
    )
    await db.close()
    for p in real.glob("*.sql"):
        (mig / p.name).write_text(p.read_text())
    db = await Database.open(tmp_path / "t.db", mig)
    rows = await db.fetchall("SELECT * FROM save_steps ORDER BY step")
    assert [
        (r["step"], r["homebox_id"], r["marker"], r["outcome"], r["attempts"]) for r in rows
    ] == [
        ("create", "hb", "m", "done", 2),
        ("photo:p", None, None, "started", 0),
    ]
    await db.execute("UPDATE save_steps SET outcome = 'skipped' WHERE step = 'photo:p'")
    await db.close()
