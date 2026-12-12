import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_.*\.sql$")


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


class Database:
    """One aiosqlite connection in autocommit mode; transactions are always explicit."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn
        # A single connection is shared, so a transaction must not interleave with other work.
        self._lock = asyncio.Lock()

    @classmethod
    async def open(cls, path: Path | str, migrations_dir: Path | str | None = None) -> "Database":
        conn = await aiosqlite.connect(str(path), isolation_level=None)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA busy_timeout=5000")
        db = cls(conn)
        try:
            await db._migrate(Path(migrations_dir) if migrations_dir else _MIGRATIONS_DIR)
        except Exception:
            await conn.close()
            raise
        return db

    async def close(self) -> None:
        await self._conn.close()

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        async with self._lock:
            await self._conn.execute(sql, params)

    async def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> aiosqlite.Row | None:
        async with self._lock:
            cur = await self._conn.execute(sql, params)
            return await cur.fetchone()

    async def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        async with self._lock:
            cur = await self._conn.execute(sql, params)
            return list(await cur.fetchall())

    async def execute_atomic(self, statements: list[tuple[str, tuple[Any, ...]]]) -> None:
        """Run all statements in one transaction; any failure rolls everything back."""
        async with self._lock:
            await self._conn.execute("BEGIN")
            try:
                for sql, params in statements:
                    await self._conn.execute(sql, params)
            except BaseException:
                await self._conn.execute("ROLLBACK")
                raise
            await self._conn.execute("COMMIT")

    async def _migrate(self, migrations_dir: Path) -> None:
        await self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        cur = await self._conn.execute("SELECT version FROM schema_migrations")
        # Set membership, not MAX(): a migration merged in below an applied one must still run.
        applied = {row[0] for row in await cur.fetchall()}
        for version, path in self._discover(migrations_dir):
            if version in applied:
                continue
            await self._conn.execute("BEGIN")
            try:
                for statement in self._split(path.read_text()):
                    await self._conn.execute(statement)
                await self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utcnow()),
                )
            except BaseException:
                await self._conn.execute("ROLLBACK")
                raise
            await self._conn.execute("COMMIT")

    @staticmethod
    def _split(sql: str) -> list[str]:
        # DDL only: assumes no ';' or '--' inside string literals.
        lines = [line.split("--", 1)[0] for line in sql.splitlines()]
        return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]

    @staticmethod
    def _discover(migrations_dir: Path) -> list[tuple[int, Path]]:
        found: dict[int, Path] = {}
        for path in sorted(migrations_dir.glob("*.sql")):
            match = _MIGRATION_FILE_RE.match(path.name)
            if not match:
                continue
            version = int(match.group(1))
            if version in found:
                raise ValueError(
                    f"duplicate migration version {version}: "
                    f"{found[version].name!r} and {path.name!r}"
                )
            found[version] = path
        return sorted(found.items())
