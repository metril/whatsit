import pytest
from pydantic import ValidationError

from whatsit.db import Database
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore


@pytest.fixture
async def store(tmp_path):
    db = await Database.open(tmp_path / "s.db")
    yield await SettingsStore.load(db, SecretBox.open(tmp_path, has_secrets=False))
    await db.close()


async def test_update_is_all_or_nothing(store):
    await store.update({"ai_model": "m1"})
    with pytest.raises(ValidationError):
        await store.update({"ai_model": "m2", "homebox_url": "ftp://nope"})
    assert store.get().ai_model == "m1"


async def test_unknown_setting_rejected(store):
    with pytest.raises(ValidationError):
        await store.update({"nonsense": 1})


async def test_public_update_refuses_oidc_and_session_fields(store):
    for key in ("oidc_issuer", "oidc_client_secret", "oidc_active", "session_secret"):
        with pytest.raises(ValidationError):
            await store.update({key: "x"})
    await store.update_internal(
        {"oidc_issuer": "https://id.example.com/", "oidc_active": True, "session_secret": "s"}
    )
    v = store.get()
    assert (v.oidc_issuer, v.oidc_active, v.session_secret) == ("https://id.example.com", True, "s")


async def test_null_clears(store):
    await store.update({"homebox_url": "https://h.example.com", "anthropic_key": "k"})
    await store.update({"homebox_url": None, "anthropic_key": None})
    v = store.get()
    assert v.homebox_url is None and v.anthropic_key is None


async def test_values_survive_reload(store):
    await store.update({"compat_key": "k", "monthly_limit_usd": 5, "ai_provider": "ollama"})
    again = await SettingsStore.load(store._db, store._box)
    assert (again.get().compat_key, again.get().monthly_limit_usd) == ("k", 5)
    assert again.get().ai_provider == "ollama"


async def test_urls_are_http_and_lose_trailing_slash(store):
    await store.update({"homebox_url": "https://h.example.com/base//"})
    assert store.get().homebox_url == "https://h.example.com/base"
    for bad in ("ftp://x.example.com", "javascript:alert(1)", "https://", "example.com", ""):
        with pytest.raises(ValidationError):
            await store.update({"paperless_url": bad})


async def test_monthly_limit_must_not_be_negative(store):
    with pytest.raises(ValidationError):
        await store.update({"monthly_limit_usd": -1})
    await store.update({"monthly_limit_usd": 0})
    assert store.get().monthly_limit_usd == 0
