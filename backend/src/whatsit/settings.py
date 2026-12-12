import json
from dataclasses import dataclass, fields

from whatsit.db import Database
from whatsit.schemas import InternalSettingsIn, SettingsIn
from whatsit.secretbox import SecretBox

SECRET_KEYS = frozenset(
    {
        "labelmaker_key",
        "anthropic_key",
        "openai_key",
        "gemini_key",
        "compat_key",
        "oidc_client_secret",
        "session_secret",
    }
)


@dataclass(frozen=True)
class SettingsValues:
    public_url: str | None = None
    homebox_url: str | None = None
    paperless_url: str | None = None
    labelmaker_url: str | None = None
    labelmaker_key: str | None = None
    ai_provider: str | None = None
    ai_model: str | None = None
    monthly_limit_usd: float | None = None
    anthropic_key: str | None = None
    openai_key: str | None = None
    gemini_key: str | None = None
    ollama_url: str | None = None
    compat_url: str | None = None
    compat_key: str | None = None
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_admin_group: str | None = None
    oidc_active: bool | None = None
    session_secret: str | None = None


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
        await self._write(SettingsIn.model_validate(changes))

    async def update_internal(self, changes: dict[str, object]) -> None:
        """Auth flow only: update() plus oidc_* and session_secret."""
        await self._write(InternalSettingsIn.model_validate(changes))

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
        await self._db.execute_atomic(statements)
        self._values = SettingsValues(**{**self._values.__dict__, **changed})


_UPSERT = (
    "INSERT INTO settings (key, value, encrypted) VALUES (?, ?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = excluded.encrypted"
)
