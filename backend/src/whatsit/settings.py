import asyncio
import json
from dataclasses import dataclass, field, fields
from typing import Any

from pydantic import ValidationError

from whatsit.db import Database
from whatsit.errors import ApiError, describe_errors
from whatsit.schemas import InternalSettingsIn, SettingsIn
from whatsit.secretbox import SecretBox


def _secret() -> Any:
    # repr=False keeps it out of logs and tracebacks; the metadata decides encryption in the table.
    return field(default=None, repr=False, metadata={"secret": True})


@dataclass(frozen=True)
class SettingsValues:
    public_url: str | None = None
    homebox_url: str | None = None
    paperless_url: str | None = None
    labelmaker_url: str | None = None
    labelmaker_key: str | None = _secret()
    ai_provider: str | None = None
    ai_model: str | None = None
    monthly_limit_usd: float | None = None
    anthropic_key: str | None = _secret()
    openai_key: str | None = _secret()
    gemini_key: str | None = _secret()
    ollama_url: str | None = None
    compat_url: str | None = None
    compat_key: str | None = _secret()
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = _secret()
    oidc_admin_group: str | None = None
    oidc_active: bool | None = None
    session_secret: str | None = _secret()


SECRET_KEYS = frozenset(f.name for f in fields(SettingsValues) if f.metadata.get("secret"))
_KNOWN = {f.name for f in fields(SettingsValues)}


class SettingsStore:
    """In-memory snapshot of the settings table; secrets are encrypted on disk only."""

    def __init__(self, db: Database, box: SecretBox, values: SettingsValues) -> None:
        self._db = db
        self._box = box
        self._values = values

    @classmethod
    async def load(cls, db: Database, box: SecretBox) -> "SettingsStore":
        found: dict[str, object] = {}
        for row in await db.fetchall("SELECT key, value, encrypted FROM settings"):
            if row["key"] not in _KNOWN:
                continue
            raw = box.decrypt(row["value"]) if row["encrypted"] else row["value"]
            found[row["key"]] = raw if row["encrypted"] else json.loads(raw)
        return cls(db, box, SettingsValues(**found))

    def get(self) -> SettingsValues:
        return self._values

    async def update(self, changes: dict[str, object]) -> None:
        """Public path (settings API): oidc_* and session_secret are rejected as unknown."""
        await self._write(self._parse(SettingsIn, changes))

    async def update_internal(self, changes: dict[str, object]) -> None:
        """Auth flow only: update() plus oidc_* and session_secret."""
        await self._write(self._parse(InternalSettingsIn, changes))

    @staticmethod
    def _parse[M: SettingsIn](model: type[M], changes: dict[str, object]) -> M:
        try:
            return model.model_validate(changes)
        except ValidationError as exc:
            raise ApiError(422, "validation_error", describe_errors(exc.errors())) from None

    async def _write(self, parsed: SettingsIn) -> None:
        # Validation already passed for every key; now write all in one transaction.
        changed = parsed.model_dump(exclude_unset=True)
        statements: list[tuple[str, tuple[object, ...]]] = []
        for key, value in changed.items():
            if value is None:
                statements.append(("DELETE FROM settings WHERE key = ?", (key,)))
            elif key in SECRET_KEYS:
                statements.append((_UPSERT, (key, self._box.encrypt(value), 1)))
            else:
                statements.append((_UPSERT, (key, json.dumps(value), 0)))

        async def commit() -> None:
            await self._db.execute_atomic(statements)
            self._values = SettingsValues(**{**self._values.__dict__, **changed})

        # Shielded: if the caller is cancelled during COMMIT the database still takes the
        # change, so memory must follow it rather than keep the old value until restart.
        await asyncio.shield(asyncio.ensure_future(commit()))


_UPSERT = (
    "INSERT INTO settings (key, value, encrypted) VALUES (?, ?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = excluded.encrypted"
)
