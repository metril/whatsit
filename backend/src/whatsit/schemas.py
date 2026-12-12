from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

Provider = Literal["anthropic", "openai", "gemini", "ollama", "openai_compat"]


def clean_url(value: str | None) -> str | None:
    if value is None:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc or any(c.isspace() for c in value):
        raise ValueError("must be an http(s) URL, e.g. https://example.com")
    return value.rstrip("/")


class SettingsIn(BaseModel):
    """What the settings API may change. null clears; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    public_url: str | None = None
    homebox_url: str | None = None
    paperless_url: str | None = None
    labelmaker_url: str | None = None
    labelmaker_key: str | None = None
    ai_provider: Provider | None = None
    ai_model: str | None = None
    monthly_limit_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    anthropic_key: str | None = None
    openai_key: str | None = None
    gemini_key: str | None = None
    ollama_url: str | None = None
    compat_url: str | None = None
    compat_key: str | None = None

    @field_validator(
        "public_url", "homebox_url", "paperless_url", "labelmaker_url", "ollama_url", "compat_url"
    )
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return clean_url(value)


class InternalSettingsIn(SettingsIn):
    """Fields only the auth flow may write; never exposed through the settings API."""

    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_admin_group: str | None = None
    oidc_active: bool | None = None
    session_secret: str | None = None

    @field_validator("oidc_issuer")
    @classmethod
    def _issuer(cls, value: str | None) -> str | None:
        return clean_url(value)
