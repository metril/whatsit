from typing import Annotated, Any

from fastapi import APIRouter, Body, Request

from whatsit.auth import AdminUser
from whatsit.errors import ApiError
from whatsit.schemas import AiOut, OidcOut, SecretState, Settings, TestResult
from whatsit.services import ai, labelmaker
from whatsit.settings import SettingsValues

router = APIRouter(prefix="/api/v1/settings")

AI_SERVICES = frozenset({"anthropic", "openai", "gemini", "ollama", "openai_compat"})


def _secret(value: str | None) -> SecretState:
    return SecretState(set=bool(value))


def present(v: SettingsValues) -> Settings:
    """Only whether a secret is set, never its value."""
    return Settings(
        public_url=v.public_url,
        oidc=OidcOut(
            issuer=v.oidc_issuer,
            client_id=v.oidc_client_id,
            client_secret=_secret(v.oidc_client_secret),
            admin_group=v.oidc_admin_group,
            active=bool(v.oidc_active),
        ),
        homebox_url=v.homebox_url,
        paperless_url=v.paperless_url,
        labelmaker_url=v.labelmaker_url,
        labelmaker_key=_secret(v.labelmaker_key),
        ai=AiOut(
            provider=v.ai_provider,
            model=v.ai_model,
            monthly_limit_usd=v.monthly_limit_usd,
            anthropic_key=_secret(v.anthropic_key),
            openai_key=_secret(v.openai_key),
            gemini_key=_secret(v.gemini_key),
            ollama_url=v.ollama_url,
            compat_url=v.compat_url,
            compat_key=_secret(v.compat_key),
        ),
    )


@router.get("")
async def get_settings(request: Request, _: AdminUser) -> Settings:
    return present(request.app.state.settings.get())


@router.put("")
async def put_settings(
    request: Request, _: AdminUser, changes: Annotated[dict[str, Any], Body()]
) -> Settings:
    # update() validates everything before writing anything, and refuses oidc_* and
    # session_secret. Changing a service address also drops what was saved for the old one.
    store = request.app.state.settings
    await store.update(changes)
    return present(store.get())


@router.post("/test/{service}", response_model_exclude_none=True)
async def test_service(service: str, request: Request, _: AdminUser) -> TestResult:
    # Tests the saved values, so a typed-but-unsaved key is never sent anywhere.
    values = request.app.state.settings.get()
    if service in AI_SERVICES:
        return await ai.check(service, values)
    if service == "labelmaker":
        if not values.labelmaker_url or not values.labelmaker_key:
            return TestResult(ok=False, message="Save the label maker address and key first.")
        return await labelmaker.check(values.labelmaker_url, values.labelmaker_key)
    raise ApiError(404, "not_found", "Not found")
