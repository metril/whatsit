import asyncio
import re
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_.*\.sql$")


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


async def _transaction(conn: aiosqlite.Connection, work: Callable[[], Awaitable[None]]) -> None:
    """BEGIN, work and COMMIT as one unit; a failure or cancellation before COMMIT rolls back.

    Cancellation during COMMIT itself cannot be undone: the statement is already queued on the
    database thread and may commit. Callers that mirror the result in memory must shield this.
    """
    try:
        await conn.execute("BEGIN")
        await work()
        await conn.execute("COMMIT")
    except BaseException:
        # Always send ROLLBACK, even if BEGIN was cancelled while still queued on the database
        # thread: operations run in order, so the rollback lands after it. It must finish before
        # the caller releases its lock, so a cancel here is deferred and re-raised afterwards.
        rollback = asyncio.ensure_future(conn.execute("ROLLBACK"))
        cancelled = False
        while not rollback.done():
            try:
                await asyncio.shield(rollback)
            except asyncio.CancelledError:
                cancelled = True
                continue
            except sqlite3.OperationalError:
                break
        if rollback.done() and not rollback.cancelled():
            rollback.exception()  # "no transaction is active" is expected and ignored
        if cancelled:
            # The rollback is done; a cancel that arrived meanwhile wins over the original error.
            raise asyncio.CancelledError from None
        raise


class Database:
    """One aiosqlite connection in autocommit mode; transactions are always explicit."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn
        # A single connection is shared, so a transaction must not interleave with other work.
        self._lock = asyncio.Lock()

    @classmethod
    async def open(
        cls, path: Path | str, migrations_dir: Path | str | None = None, *, migrate: bool = True
    ) -> "Database":
        """`migrate=False` opens a database as it is and refuses one of another version."""
        conn = await aiosqlite.connect(str(path), isolation_level=None)
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute("PRAGMA synchronous=FULL")  # a confirmed photo survives a power cut
            await conn.execute("PRAGMA foreign_keys=ON")
            await conn.execute("PRAGMA busy_timeout=5000")
            db = cls(conn)
            folder = Path(migrations_dir) if migrations_dir else _MIGRATIONS_DIR
            await (db._migrate(folder) if migrate else db._require_version(folder))
        except BaseException:
            # aiosqlite's thread is non-daemon: a leaked connection hangs the process on exit.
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

            async def work() -> None:
                for sql, params in statements:
                    await self._conn.execute(sql, params)

            await _transaction(self._conn, work)

    async def fetch_atomic(
        self, statements: list[tuple[str, tuple[Any, ...]]]
    ) -> list[list[aiosqlite.Row]]:
        """Like `execute_atomic`, and each statement's rows (its RETURNING) come back."""
        out: list[list[aiosqlite.Row]] = []
        async with self._lock:

            async def work() -> None:
                for sql, params in statements:
                    cur = await self._conn.execute(sql, params)
                    out.append(list(await cur.fetchall()))

            await _transaction(self._conn, work)
        return out

    async def _require_version(self, migrations_dir: Path) -> None:
        """Change nothing: the applied migrations must be exactly the ones this version knows."""
        cur = await self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        )
        applied: set[int] = set()
        if await cur.fetchone():
            cur = await self._conn.execute("SELECT version FROM schema_migrations")
            applied = {row[0] for row in await cur.fetchall()}
        known = {version for version, _ in self._discover(migrations_dir)}
        if applied != known:
            raise RuntimeError(
                "The database is not at the version this whatsit expects, and this command "
                "never upgrades it. Run the same version of whatsit as the app."
            )

    async def _migrate(self, migrations_dir: Path) -> None:
        await self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        cur = await self._conn.execute("SELECT version FROM schema_migrations")
        # Set membership, not MAX(): a migration merged in below an applied one must still run.
        applied = {row[0] for row in await cur.fetchall()}
        known = self._discover(migrations_dir)
        unknown = sorted(applied - {version for version, _ in known})
        if unknown:
            # Running an older release on a newer schema could corrupt data quietly.
            newest = max((version for version, _ in known), default=0)
            raise RuntimeError(
                "The database was changed by a newer version of whatsit (it has migration "
                f"{unknown[-1]}, this version knows up to {newest}). "
                "Downgrading is not supported: run the newer version, or restore a backup "
                "made before the upgrade."
            )
        for version, path in known:
            if version in applied:
                continue
            statements = self._split(path.read_text())

            async def work(version=version, statements=statements) -> None:
                for statement in statements:
                    await self._conn.execute(statement)
                await self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utcnow()),
                )

            await self._run_migration(version, work)

    async def _violations(self) -> list[tuple[str, str, int]]:
        """(table, parent table, row count) for each broken foreign key; never row contents."""
        cur = await self._conn.execute("PRAGMA foreign_key_check")
        counts: dict[tuple[str, str], int] = {}
        for row in await cur.fetchall():
            key = (str(row[0]), str(row[2]))
            counts[key] = counts.get(key, 0) + 1
        return [(table, parent, n) for (table, parent), n in counts.items()]

    @staticmethod
    def _describe(found: list[tuple[str, str, int]]) -> str:
        return ", ".join(f"{n} in {table} (parent {parent})" for table, parent, n in found)

    async def _run_migration(self, version: int, work: Callable[[], Awaitable[None]]) -> None:
        """One migration with foreign keys off, so rebuilding a parent table keeps its children.

        The pragma is ignored inside a transaction, so it is set before BEGIN. Rows that already
        break a foreign key stop the upgrade before it starts; rows it breaks roll it back before
        COMMIT. Foreign keys are switched back on afterwards, whatever happened, and checked.
        """
        await self._conn.execute("PRAGMA foreign_keys=OFF")

        async def checked() -> None:
            if found := await self._violations():
                raise RuntimeError(
                    "The database already has rows that break a foreign key "
                    f"({self._describe(found)}), so upgrade {version} was not started and "
                    "whatsit will not start. Restore a backup or report this."
                )
            await work()
            if found := await self._violations():
                raise RuntimeError(
                    f"Database upgrade {version} left rows that break a foreign key "
                    f"({self._describe(found)}), so it was rolled back and whatsit will not "
                    "start. Restore a backup or report this."
                )

        try:
            await _transaction(self._conn, checked)
        except BaseException:
            await self._foreign_keys_on()  # never hides the error that is already propagating
            raise
        await self._foreign_keys_on()
        cur = await self._conn.execute("PRAGMA foreign_keys")
        row = await cur.fetchone()
        if not row or row[0] != 1:
            raise RuntimeError(
                "Foreign key checks could not be switched back on after a database upgrade, "
                "so whatsit will not start."
            )

    async def _foreign_keys_on(self) -> None:
        # Keep trying if cancelled: the connection must never be used with checks off.
        restore = asyncio.ensure_future(self._conn.execute("PRAGMA foreign_keys=ON"))
        cancelled = False
        while not restore.done():
            try:
                await asyncio.shield(restore)
            except asyncio.CancelledError:
                cancelled = True
            except sqlite3.Error:
                break
        if restore.done() and not restore.cancelled():
            restore.exception()
        if cancelled:
            raise asyncio.CancelledError from None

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
