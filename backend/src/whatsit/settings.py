import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields
from typing import Any
from urllib.parse import urlsplit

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
    label_tape: dict = field(default_factory=lambda: {"width_mm": 12.0, "family": "tze"})
    ai_provider: str | None = None
    ai_model: str | None = None
    monthly_limit_usd: float | None = None
    ai_send_tags: bool = True
    ai_mode: str = "continuous"  # what a new shoot starts with: continuous or batch
    barcode_lookup: bool = True
    photo_keep_days: int = 30
    ai_prices: dict = field(default_factory=dict)  # only what the admin changed
    field_rules: dict = field(default_factory=dict)  # FieldRules, as saved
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
    photos_id: str | None = None  # which photos folder this database belongs to


# What a server address vouches for. Changing the address to a different server drops these in the
# same transaction, so a credential is never sent to a server its owner did not hand it to.
USER_TOKENS = {
    "homebox_url": "homebox",
    "paperless_url": "paperless",
}  # users.<name>_token/_account
ADMIN_SECRETS = {"labelmaker_url": "labelmaker_key", "compat_url": "compat_key"}  # ollama has none

_DEFAULT_PORTS = {"http": 80, "https": 443}


def same_server(a: str | None, b: str | None) -> bool:
    """Equivalent addresses: host case and a default port do not make a different server."""
    if a is None or b is None:
        return a == b

    def key(url: str) -> tuple:
        try:
            parts = urlsplit(url)
            port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
            return parts.scheme.lower(), parts.hostname, port, parts.path.rstrip("/")
        except ValueError:
            return (url,)

    return key(a) == key(b)


SECRET_KEYS = frozenset(f.name for f in fields(SettingsValues) if f.metadata.get("secret"))
_KNOWN = {f.name for f in fields(SettingsValues)}


class SettingsStore:
    """In-memory snapshot of the settings table; secrets are encrypted on disk only."""

    def __init__(self, db: Database, box: SecretBox, values: SettingsValues) -> None:
        self._db = db
        self._box = box
        self._values = values
        # Writers, and anything that must see a stable server address, take turns on this.
        self._lock = asyncio.Lock()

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
        await self.run_exclusive(lambda: self._write_locked(parsed))

    async def run_exclusive[T](self, work: Callable[[], Awaitable[T]]) -> T:
        """Run `work` holding the settings lock, to the end even if the caller is cancelled.

        The lock lives inside the shielded task: a cancelled caller must not free it while a
        commit is still running, or a token could be saved against a server that just changed.
        """

        async def locked() -> T:
            async with self._lock:
                return await work()

        return await asyncio.shield(asyncio.ensure_future(locked()))

    async def _write_locked(self, parsed: SettingsIn) -> None:
        # Validation already passed for every key; now write all in one transaction.
        changed = parsed.model_dump(exclude_unset=True)
        statements: list[tuple[str, tuple[object, ...]]] = []
        old = self._values
        if (
            "public_url" in changed
            and changed["public_url"] is None
            and changed.get("oidc_active", old.oidc_active)
        ):
            raise ApiError(
                422,
                "validation_error",
                "public_url: The public address is needed for sign-in and cannot be cleared "
                "while sign-in is set up.",
            )
        for url_key, service in USER_TOKENS.items():
            if url_key in changed and not same_server(changed[url_key], getattr(old, url_key)):
                statements.append(
                    (
                        f"UPDATE users SET {service}_token = NULL, {service}_account = NULL "
                        f"WHERE {service}_token IS NOT NULL OR {service}_account IS NOT NULL",
                        (),
                    )
                )
                if service == "paperless":
                    # What people chose to follow was found with tokens for the old server.
                    statements.append(("DELETE FROM document_choices", ()))
                    statements.append(
                        ("DELETE FROM receipts WHERE state NOT IN ('saved', 'saving')", ())
                    )
                if service == "homebox":
                    # Nobody's key was made for the new server, so nobody's access carries over.
                    statements.append(("UPDATE users SET homebox_rejected_at = NULL", ()))
                    statements.append(("DELETE FROM memberships", ()))
                    statements.append(("DELETE FROM collection_tags", ()))
        for url_key, secret_key in ADMIN_SECRETS.items():
            before = getattr(old, url_key)
            # A key saved before any address existed was never sent anywhere: keep it.
            if (
                url_key in changed
                and before is not None
                and not same_server(changed[url_key], before)
                and secret_key not in changed
            ):
                changed[secret_key] = None
        for key, value in changed.items():
            if value is None:
                statements.append(("DELETE FROM settings WHERE key = ?", (key,)))
            elif key in SECRET_KEYS:
                statements.append((_UPSERT, (key, self._box.encrypt(value), 1)))
            else:
                statements.append((_UPSERT, (key, json.dumps(value), 0)))

        await self._db.execute_atomic(statements)
        merged = {**self._values.__dict__, **changed}
        if merged["ai_send_tags"] is None:  # cleared: back to the default
            merged["ai_send_tags"] = True
        if merged["ai_mode"] is None:
            merged["ai_mode"] = "continuous"
        if merged["barcode_lookup"] is None:
            merged["barcode_lookup"] = True
        if merged["label_tape"] is None:
            merged["label_tape"] = SettingsValues().label_tape
        if merged["field_rules"] is None:
            merged["field_rules"] = {}
        if merged["photo_keep_days"] is None:
            merged["photo_keep_days"] = SettingsValues.photo_keep_days
        self._values = SettingsValues(**merged)

    async def set_price(self, name: str, input_usd: float | None, output_usd: float | None) -> None:
        """Save one edited price (name is `prices.key`); both None puts the default back.
        Only this path writes ai_prices."""

        async def work() -> None:
            edited = dict(self._values.ai_prices)
            if input_usd is None or output_usd is None:
                edited.pop(name, None)
            else:
                edited[name] = [input_usd, output_usd]
            if edited:
                await self._db.execute_atomic([(_UPSERT, ("ai_prices", json.dumps(edited), 0))])
            else:
                await self._db.execute("DELETE FROM settings WHERE key = 'ai_prices'")
            self._values = SettingsValues(**{**self._values.__dict__, "ai_prices": edited})

        await self.run_exclusive(work)


_UPSERT = (
    "INSERT INTO settings (key, value, encrypted) VALUES (?, ?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = excluded.encrypted"
)
