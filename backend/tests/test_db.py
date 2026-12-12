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
