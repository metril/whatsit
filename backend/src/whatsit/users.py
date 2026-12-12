from typing import NamedTuple

from whatsit.db import Database, utcnow
from whatsit.schemas import User

LOCAL_ISSUER = "local"
SETUP_SUBJECT = "setup"


class Account(NamedTuple):
    user: User
    issuer: str


def _user(row) -> User:
    return User(id=row["id"], name=row["name"], email=row["email"], is_admin=bool(row["is_admin"]))


async def upsert_user(
    db: Database, issuer: str, subject: str, name: str, email: str | None, is_admin: bool
) -> User:
    """Identity is (issuer, subject); name, email and admin are refreshed on every sign-in."""
    now = utcnow()
    rows = await db.fetchall(
        "INSERT INTO users (issuer, subject, name, email, is_admin, created_at, last_login_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(issuer, subject) DO UPDATE SET name = excluded.name, "
        "email = excluded.email, is_admin = excluded.is_admin, "
        "last_login_at = excluded.last_login_at "
        "RETURNING id, name, email, is_admin",
        (issuer, subject, name, email, int(is_admin), now, now),
    )
    return _user(rows[0])


async def get_account(db: Database, user_id: int) -> Account | None:
    row = await db.fetchone(
        "SELECT id, issuer, name, email, is_admin FROM users WHERE id = ?", (user_id,)
    )
    return Account(_user(row), row["issuer"]) if row else None


async def get_user(db: Database, user_id: int) -> User | None:
    row = await db.fetchone("SELECT id, name, email, is_admin FROM users WHERE id = ?", (user_id,))
    return _user(row) if row else None
