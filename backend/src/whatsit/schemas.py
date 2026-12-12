from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

Provider = Literal["anthropic", "openai", "gemini", "ollama", "openai_compat"]


def check_url(value: str | None) -> str | None:
    # Messages must never include the value: it ends up in API responses and logs.
    if value is None:
        return None
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises for a port that is not a number in 0-65535
    except ValueError:  # its own message quotes part of the URL, credentials included
        raise ValueError("must be an http(s) URL, e.g. https://example.com") from None
    if parts.scheme not in ("http", "https") or not parts.netloc or any(c.isspace() for c in value):
        raise ValueError("must be an http(s) URL, e.g. https://example.com")
    return value


def clean_url(value: str | None) -> str | None:
    value = check_url(value)
    return value.rstrip("/") if value else value


def _not_blank(value: str | None) -> str | None:
    if value is not None and not value.strip():
        raise ValueError("must not be blank; send null to clear")
    return value


# Secret fields: never shown in a repr, and a blank value is an error (only null clears).
Secret = Annotated[str | None, Field(repr=False), AfterValidator(_not_blank)]


class SettingsIn(BaseModel):
    """What the settings API may change. null clears; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    public_url: str | None = None
    homebox_url: str | None = None
    paperless_url: str | None = None
    labelmaker_url: str | None = None
    labelmaker_key: Secret = None
    ai_provider: Provider | None = None
    ai_model: str | None = None
    monthly_limit_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    anthropic_key: Secret = None
    openai_key: Secret = None
    gemini_key: Secret = None
    ollama_url: str | None = None
    compat_url: str | None = None
    compat_key: Secret = None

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
    oidc_client_secret: Secret = None
    oidc_admin_group: str | None = None
    oidc_active: bool | None = None
    session_secret: Secret = None

    @field_validator("oidc_issuer")
    @classmethod
    def _issuer(cls, value: str | None) -> str | None:
        # Kept exactly as entered: OIDC compares issuers exactly, and some end in a slash.
        return check_url(value)


class User(BaseModel):
    id: int
    name: str
    email: str | None
    is_admin: bool


class Me(BaseModel):
    state: Literal["setup", "signed_out", "signed_in"]
    user: User | None = None


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    code: str


class OidcIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    issuer: str
    client_id: str = Field(min_length=1)
    client_secret: Secret = None
    admin_group: str = Field(min_length=1)

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        # Exactly as entered: the provider's issuer is compared character for character.
        return check_url(value) or value


class TestResult(BaseModel):
    __test__ = False  # not a pytest class, despite the name

    ok: bool
    message: str
    models: list[str] | None = None


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    token: Secret

    @field_validator("token")
    @classmethod
    def _required(cls, value: str | None) -> str:
        if not value:
            raise ValueError("a token is required")
        return value


class SecretState(BaseModel):
    set: bool


class OidcOut(BaseModel):
    issuer: str | None
    client_id: str | None
    client_secret: SecretState
    admin_group: str | None
    active: bool


class AiOut(BaseModel):
    provider: Provider | None
    model: str | None
    monthly_limit_usd: float | None
    anthropic_key: SecretState
    openai_key: SecretState
    gemini_key: SecretState
    ollama_url: str | None
    compat_url: str | None
    compat_key: SecretState


class Settings(BaseModel):
    public_url: str | None
    oidc: OidcOut
    homebox_url: str | None
    paperless_url: str | None
    labelmaker_url: str | None
    labelmaker_key: SecretState
    ai: AiOut


class Conn(BaseModel):
    server_configured: bool
    connected: bool
    account: str | None


class Connections(BaseModel):
    homebox: Conn
    paperless: Conn
