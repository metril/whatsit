from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Body, Query, Request
from pydantic import ValidationError

from whatsit.ai import prices
from whatsit.auth import AdminUser
from whatsit.errors import ApiError
from whatsit.routes_labels import tapes_of
from whatsit.schemas import (
    AiOut,
    FieldRules,
    OidcOut,
    Price,
    PriceIn,
    PriceList,
    SecretState,
    Settings,
    Tape,
    TestResult,
    Usage,
)
from whatsit.services import ai, labelmaker
from whatsit.settings import SettingsValues

router = APIRouter(prefix="/api/v1/settings")

AI_SERVICES = frozenset({"anthropic", "openai", "gemini", "ollama", "openai_compat"})


def _secret(value: str | None) -> SecretState:
    return SecretState(set=bool(value))


def present(v: SettingsValues, note: str | None = None) -> Settings:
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
        label_tape=Tape.model_validate(v.label_tape),
        photo_keep_days=v.photo_keep_days,
        photos_note=note,
        ai=AiOut(
            provider=v.ai_provider,
            model=v.ai_model,
            monthly_limit_usd=v.monthly_limit_usd,
            ai_send_tags=v.ai_send_tags,
            ai_mode=v.ai_mode,
            barcode_lookup=v.barcode_lookup,
            anthropic_key=_secret(v.anthropic_key),
            openai_key=_secret(v.openai_key),
            gemini_key=_secret(v.gemini_key),
            ollama_url=v.ollama_url,
            compat_url=v.compat_url,
            compat_key=_secret(v.compat_key),
        ),
        field_rules=FieldRules.model_validate(v.field_rules),
    )


@router.get("")
async def get_settings(request: Request, _: AdminUser) -> Settings:
    return present(request.app.state.settings.get(), request.app.state.storage_note)


@router.put("")
async def put_settings(
    request: Request, _: AdminUser, changes: Annotated[dict[str, Any], Body()]
) -> Settings:
    # update() validates everything before writing anything, and refuses oidc_* and
    # session_secret. Changing a service address also drops what was saved for the old one.
    store = request.app.state.settings
    await _check_tape(store.get(), changes)
    await store.update(changes)
    request.app.state.jobs.wake()
    request.app.state.saver.wake()  # a new Homebox address may let a waiting save go on
    return present(store.get(), request.app.state.storage_note)


async def _check_tape(values: SettingsValues, changes: dict[str, Any]) -> None:
    """A tape is chosen from the ones the saved label maker offers."""
    try:
        tape = Tape.model_validate(changes.get("label_tape"))
    except ValidationError:
        return  # null clears it; a malformed one is refused with the rest of the body
    # The label maker given in the same request, when there is one.
    url = changes.get("labelmaker_url", values.labelmaker_url)
    key = changes.get("labelmaker_key", values.labelmaker_key)
    if url != values.labelmaker_url and "labelmaker_key" not in changes:
        key = None  # a new address never gets the old key
    if tape not in await tapes_of(SimpleNamespace(labelmaker_url=url, labelmaker_key=key)):
        raise ApiError(422, "unknown_tape", "The label maker has no such tape.")


def price_list(v: SettingsValues) -> PriceList:
    rows: dict[str, Price] = {}
    for provider, models in prices.DEFAULTS.items():
        for model, (i, o) in models.items():
            rows[prices.key(provider, model)] = Price(
                provider=provider, model=model, input_usd=i, output_usd=o, edited=False
            )
    for name, (i, o) in v.ai_prices.items():
        provider, model = name.split(":", 1)
        rows[name] = Price(provider=provider, model=model, input_usd=i, output_usd=o, edited=True)
    return PriceList(checked=prices.CHECKED, prices=list(rows.values()))


@router.get("/prices")
async def get_prices(request: Request, _: AdminUser) -> PriceList:
    return price_list(request.app.state.settings.get())


@router.put("/prices")
async def put_price(request: Request, _: AdminUser, body: PriceIn) -> PriceList:
    store = request.app.state.settings
    await store.set_price(prices.key(body.provider, body.model), body.input_usd, body.output_usd)
    request.app.state.jobs.wake()
    return price_list(store.get())


@router.get("/usage")
async def get_usage(
    request: Request,
    _: AdminUser,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
) -> Usage:
    now = datetime.now(UTC)
    return await request.app.state.spending.usage(month or f"{now.year:04d}-{now.month:02d}")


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
