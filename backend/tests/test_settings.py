import asyncio
import traceback

import pytest

from whatsit.db import Database
from whatsit.errors import ApiError
from whatsit.secretbox import SecretBox
from whatsit.settings import SECRET_KEYS, SettingsStore


@pytest.fixture
async def store(tmp_path):
    db = await Database.open(tmp_path / "s.db")
    yield await SettingsStore.load(db, SecretBox.open(tmp_path, has_secrets=False))
    await db.close()


async def test_update_is_all_or_nothing(store):
    await store.update({"ai_model": "m1"})
    with pytest.raises(ApiError):
        await store.update({"ai_model": "m2", "homebox_url": "ftp://nope"})
    assert store.get().ai_model == "m1"


async def test_unknown_setting_rejected(store):
    with pytest.raises(ApiError):
        await store.update({"nonsense": 1})


async def test_public_update_refuses_oidc_and_session_fields(store):
    for key in ("oidc_issuer", "oidc_client_secret", "oidc_active", "session_secret"):
        with pytest.raises(ApiError):
            await store.update({key: "x"})
    await store.update_internal(
        {"oidc_issuer": "https://id.example.com/", "oidc_active": True, "session_secret": "s"}
    )
    v = store.get()
    assert (v.oidc_issuer, v.oidc_active, v.session_secret) == (
        "https://id.example.com/",
        True,
        "s",
    )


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
        with pytest.raises(ApiError):
            await store.update({"paperless_url": bad})


async def test_monthly_limit_must_not_be_negative(store):
    with pytest.raises(ApiError):
        await store.update({"monthly_limit_usd": -1})
    await store.update({"monthly_limit_usd": 0})
    assert store.get().monthly_limit_usd == 0


async def test_issuer_keeps_trailing_slash_other_urls_lose_it(store):
    await store.update_internal({"oidc_issuer": "https://id.example.com/app/"})
    assert store.get().oidc_issuer == "https://id.example.com/app/"


@pytest.mark.parametrize("blank", ["", "   "])
async def test_blank_secret_rejected_only_null_clears(store, blank):
    for key in sorted(SECRET_KEYS):
        with pytest.raises(ApiError):
            await store.update_internal({key: blank})


async def test_validation_error_names_field_not_input(store):
    with pytest.raises(ApiError) as ei:
        await store.update({"homebox_url": "ftp://leakme.example.com", "labelmaker_key": " "})
    assert ei.value.status == 422 and ei.value.code == "validation_error"
    assert "homebox_url" in ei.value.message and "labelmaker_key" in ei.value.message
    assert "leakme" not in ei.value.message
    assert ei.value.__suppress_context__
    assert ei.value.__cause__ is None
    assert "leakme" not in "".join(traceback.format_exception_only(ei.value))


async def test_secrets_hidden_from_repr(store):
    await store.update({"anthropic_key": "topsecret1", "ai_model": "m"})
    await store.update_internal({"session_secret": "topsecret2"})
    v = store.get()
    for text in (repr(v), str(v)):
        assert "topsecret" not in text and "ai_model='m'" in text


def test_secret_keys_come_from_field_metadata():
    assert {"session_secret", "oidc_client_secret", "labelmaker_key"} <= SECRET_KEYS
    assert "oidc_issuer" not in SECRET_KEYS


async def test_value_is_published_even_if_caller_is_cancelled_during_commit(store):
    conn = store._db._conn
    committing = asyncio.Event()
    real_execute = conn.execute

    async def spy(sql, *args):
        if sql == "COMMIT":
            committing.set()
        return await real_execute(sql, *args)

    conn.execute = spy
    task = asyncio.create_task(store.update({"ai_model": "new"}))
    await committing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    conn.execute = real_execute
    for _ in range(200):  # the write finishes on its own after the caller is gone
        if store.get().ai_model == "new":
            break
        await asyncio.sleep(0.01)
    row = await store._db.fetchone("SELECT value FROM settings WHERE key = 'ai_model'")
    assert row is not None and store.get().ai_model == "new"
    assert (await SettingsStore.load(store._db, store._box)).get().ai_model == "new"


async def test_url_parse_error_does_not_echo_credentials(store):
    with pytest.raises(ApiError) as ei:
        await store.update({"homebox_url": "https://us:PW@exa\u2100mple.com"})
    assert "PW" not in ei.value.message and "homebox_url" in ei.value.message


async def test_changing_the_homebox_address_empties_cached_tags(store):
    await store.update({"homebox_url": "https://hb.example.com"})
    db = store._db
    await db.execute("INSERT INTO collection_tags VALUES ('c1', '[]', 'x')")
    await store.update({"homebox_url": "https://HB.example.com:443"})  # the same server
    assert await db.fetchone("SELECT 1 FROM collection_tags")
    await store.update({"homebox_url": "https://other.example.com"})
    assert await db.fetchone("SELECT 1 FROM collection_tags") is None
