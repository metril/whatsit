import asyncio
import sqlite3
import subprocess
import sys

import pytest

from whatsit.db import Database


async def test_migrations_apply_once(tmp_path):
    path = tmp_path / "t.db"
    db = await Database.open(path)
    await db.execute("INSERT INTO settings (key, value, encrypted) VALUES ('k', 'v', 0)")
    await db.close()
    db = await Database.open(path)  # second open must not re-run or wipe anything
    rows = await db.fetchall("SELECT version FROM schema_migrations")
    assert [r["version"] for r in rows] == [1]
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
