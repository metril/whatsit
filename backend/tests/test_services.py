import logging

import httpx
import pytest
import respx

from whatsit.services import ai, homebox, labelmaker, paperless
from whatsit.settings import SettingsValues

HB = "https://homebox.example.com"
PL = "https://paperless.example.com"
LM = "https://labels.example.com"
LABEL_TYPES = [{"type": "text", "title": "Text", "category": "basic", "params_schema": {}}]


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as m:
        yield m


def hb_status(mock, version="0.27.1", **kw):
    return mock.get(f"{HB}/api/v1/status").mock(
        return_value=httpx.Response(200, json={"health": True, "build": {"version": version}}, **kw)
    )


def hb_self(mock, status=200, name="Alex"):
    body = {"item": {"name": name, "email": "a@example.com"}}
    return mock.get(f"{HB}/api/v1/users/self").mock(return_value=httpx.Response(status, json=body))


# --- Homebox ---------------------------------------------------------------------------------


async def test_homebox_ok_returns_account_and_sends_bearer(mock):
    hb_status(mock, "v0.27.1")
    route = hb_self(mock)
    r = await homebox.check(HB, "tok-1")
    assert (r.ok, r.account) == (True, "Alex")
    assert route.calls.last.request.headers["authorization"] == "Bearer tok-1"


async def test_homebox_too_old_is_explained(mock):
    hb_status(mock, "0.26.2")
    self_route = hb_self(mock)
    r = await homebox.check(HB, "tok")
    assert not r.ok and "0.26.2" in r.message and "0.27.0" in r.message
    assert not self_route.called


@pytest.mark.parametrize(
    ("version", "ok"),
    [("0.27.0-rc.1", False), ("0.27.0", True), ("0.28.0-rc.1", True), ("1.0.0", True),
     ("0.9.9", False), ("v0.27.1+build5", True)],
)  # fmt: skip
async def test_homebox_version_compare_is_numeric(mock, version, ok):
    hb_status(mock, version)
    hb_self(mock)
    assert (await homebox.check(HB, "tok")).ok is ok


@pytest.mark.parametrize("version", ["nightly", "", "latest-3"])
async def test_homebox_unparseable_version_is_not_a_crash(mock, version):
    hb_status(mock, version)
    hb_self(mock)
    r = await homebox.check(HB, "tok")
    assert not r.ok and "version" in r.message.lower()


async def test_html_response_is_not_a_500(mock):
    mock.get(f"{HB}/api/v1/status").mock(
        return_value=httpx.Response(200, text="<html>Sign in</html>")
    )
    r = await homebox.check(HB, "tok")
    assert not r.ok and "did not look like" in r.message


async def test_redirect_is_not_followed(mock):
    mock.get(f"{HB}/api/v1/status").mock(
        return_value=httpx.Response(302, headers={"location": "https://login.example.com/"})
    )
    target = mock.get("https://login.example.com/").mock(return_value=httpx.Response(200))
    r = await homebox.check(HB, "tok")
    assert not r.ok and "redirect" in r.message.lower()
    assert not target.called and "login.example.com" not in r.message


async def test_timeout_is_explained(mock):
    mock.get(f"{HB}/api/v1/status").mock(side_effect=httpx.ReadTimeout("slow"))
    r = await homebox.check(HB, "tok")
    assert not r.ok and "timed out" in r.message.lower()


async def test_unreachable_is_explained(mock):
    mock.get(f"{HB}/api/v1/status").mock(side_effect=httpx.ConnectError("no route"))
    r = await homebox.check(HB, "tok")
    assert not r.ok and "reach" in r.message.lower()


async def test_bad_key_is_explained(mock):
    hb_status(mock)
    hb_self(mock, status=401)
    r = await homebox.check(HB, "tok")
    assert not r.ok and "token" in r.message.lower() and "rejected" in r.message.lower()


async def test_wrong_address_is_explained(mock):
    mock.get(f"{HB}/api/v1/status").mock(return_value=httpx.Response(404, text="nope"))
    r = await homebox.check(HB, "tok")
    assert not r.ok and "address" in r.message.lower()


async def test_oversized_response_is_refused(mock):
    mock.get(f"{HB}/api/v1/status").mock(return_value=httpx.Response(200, content=b"x" * 1_100_000))
    r = await homebox.check(HB, "tok")
    assert not r.ok and "too large" in r.message.lower()


# --- Paperless -------------------------------------------------------------------------------


def pl_route(mock, **kw):
    return mock.get(f"{PL}/api/ui_settings/").mock(**kw)


async def test_paperless_ok_sends_token_and_version(mock):
    route = pl_route(mock, return_value=httpx.Response(200, json={"user": {"username": "sam"}}))
    r = await paperless.check(PL, "tok-2")
    assert (r.ok, r.account) == (True, "sam")
    h = route.calls.last.request.headers
    assert h["authorization"] == "Token tok-2"
    assert h["accept"] == "application/json; version=10"


async def test_paperless_403_says_a_permission_is_missing(mock):
    pl_route(mock, return_value=httpx.Response(403, json={"detail": "x"}))
    r = await paperless.check(PL, "tok")
    assert not r.ok
    assert r.message == paperless.FORBIDDEN
    assert "view UI settings" in r.message and "rejected" not in r.message


async def test_paperless_bad_token_html_and_redirect(mock):
    pl_route(mock, return_value=httpx.Response(401, json={"detail": "x"}))
    assert "rejected" in (await paperless.check(PL, "t")).message.lower()
    pl_route(mock, return_value=httpx.Response(200, text="<html></html>"))
    assert "did not look like" in (await paperless.check(PL, "t")).message
    pl_route(mock, return_value=httpx.Response(301, headers={"location": "https://x.example.com"}))
    assert "redirect" in (await paperless.check(PL, "t")).message.lower()
    pl_route(mock, return_value=httpx.Response(200, json={"settings": {}}))
    assert not (await paperless.check(PL, "t")).ok


# --- Label maker -----------------------------------------------------------------------------


async def test_labelmaker_ok_and_bad_key(mock):
    route = mock.get(f"{LM}/api/v1/label-types").mock(
        return_value=httpx.Response(200, json=LABEL_TYPES)
    )
    assert (await labelmaker.check(LM, "k")).ok
    assert route.calls.last.request.headers["authorization"] == "Bearer k"
    route.mock(return_value=httpx.Response(403, json={}))
    r = await labelmaker.check(LM, "k")
    assert not r.ok and "rejected" in r.message.lower()


# --- AI providers ----------------------------------------------------------------------------

ANTH = "https://api.anthropic.com/v1/models"
OAI = "https://api.openai.com/v1/models"
GEM = "https://generativelanguage.googleapis.com/v1beta/models"
OLL = "https://ollama.example.com/api/tags"
CMP = "https://compat.example.com/v1/models"

VALUES = SettingsValues(
    anthropic_key="key-a",
    openai_key="key-o",
    gemini_key="key-g",
    ollama_url="https://ollama.example.com",
    compat_url="https://compat.example.com/v1",
    compat_key="key-c",
)


async def test_anthropic_lists_models_across_pages(mock):
    route = mock.get(ANTH)
    route.side_effect = [
        httpx.Response(200, json={"data": [{"id": "b"}], "has_more": True, "last_id": "b"}),
        httpx.Response(200, json={"data": [{"id": "a"}], "has_more": False, "last_id": "a"}),
    ]
    r = await ai.check("anthropic", VALUES)
    assert (r.ok, r.models) == (True, ["a", "b"])
    first, second = (c.request for c in route.calls)
    assert first.headers["x-api-key"] == "key-a" and "anthropic-version" in first.headers
    assert second.url.params["after_id"] == "b"


async def test_openai_lists_models_sorted(mock):
    route = mock.get(OAI).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "z"}, {"id": "m"}]})
    )
    r = await ai.check("openai", VALUES)
    assert r.models == ["m", "z"]
    assert route.calls.last.request.headers["authorization"] == "Bearer key-o"


async def test_gemini_lists_chat_models_across_pages(mock):
    route = mock.get(GEM)
    route.side_effect = [
        httpx.Response(
            200,
            json={
                "models": [
                    {"name": "models/g-pro", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
                ],
                "nextPageToken": "p2",
            },
        ),
        httpx.Response(
            200,
            json={
                "models": [
                    {"name": "models/g-a", "supportedGenerationMethods": ["generateContent"]}
                ]
            },
        ),
    ]
    r = await ai.check("gemini", VALUES)
    assert r.models == ["g-a", "g-pro"]
    first, second = (c.request for c in route.calls)
    assert first.headers["x-goog-api-key"] == "key-g" and "key-g" not in str(first.url)
    assert second.url.params["pageToken"] == "p2"


async def test_ollama_lists_models_and_skips_non_chat(mock):
    mock.get(OLL).mock(
        return_value=httpx.Response(
            200,
            json={
                "models": [
                    {"name": "llava:7b", "capabilities": ["completion", "vision"]},
                    {"name": "nomic-embed", "capabilities": ["embedding"]},
                    {"name": "old:1b"},
                ]
            },
        )
    )
    assert (await ai.check("ollama", VALUES)).models == ["llava:7b", "old:1b"]


async def test_compat_lists_models(mock):
    route = mock.get(CMP).mock(return_value=httpx.Response(200, json={"data": [{"id": "x"}]}))
    r = await ai.check("openai_compat", VALUES)
    assert r.models == ["x"]
    assert route.calls.last.request.headers["authorization"] == "Bearer key-c"
    no_key = SettingsValues(compat_url="https://compat.example.com/v1")
    assert (await ai.check("openai_compat", no_key)).ok
    assert "authorization" not in route.calls.last.request.headers


@pytest.mark.parametrize(
    ("service", "url"),
    [("anthropic", ANTH), ("openai", OAI), ("gemini", GEM), ("openai_compat", CMP)],
)
async def test_ai_bad_key_is_explained(mock, service, url):
    mock.get(url).mock(return_value=httpx.Response(401, json={"error": "nope key-leak"}))
    r = await ai.check(service, VALUES)
    assert not r.ok and "rejected" in r.message.lower() and "key-leak" not in r.message


async def test_ai_missing_settings_say_what_is_missing():
    r = await ai.check("anthropic", SettingsValues())
    assert not r.ok and "key" in r.message.lower()
    r = await ai.check("ollama", SettingsValues())
    assert not r.ok and "address" in r.message.lower()


async def test_logs_contain_no_secrets(mock, caplog):
    caplog.set_level(logging.DEBUG)
    body = {"error": "echo sekret-key sekret-token"}
    for url in (f"{HB}/api/v1/status", f"{PL}/api/ui_settings/", f"{LM}/api/v1/label-types",
                ANTH, OAI, GEM, CMP):  # fmt: skip
        mock.get(url).mock(return_value=httpx.Response(401, json=body))
    values = SettingsValues(
        anthropic_key="sekret-key", openai_key="sekret-key", gemini_key="sekret-key",
        compat_url="https://compat.example.com/v1", compat_key="sekret-key",
    )  # fmt: skip
    results = [
        await homebox.check(HB, "sekret-token"),
        await paperless.check(PL, "sekret-token"),
        await labelmaker.check(LM, "sekret-key"),
        *[await ai.check(s, values) for s in ("anthropic", "openai", "gemini", "openai_compat")],
    ]
    mock.get(f"{HB}/api/v1/status").mock(side_effect=httpx.ConnectError("sekret-key"))
    results.append(await homebox.check(HB, "sekret-token"))
    text = caplog.text + " ".join(r.message for r in results)
    assert "sekret" not in text
    assert all(not r.ok for r in results)
