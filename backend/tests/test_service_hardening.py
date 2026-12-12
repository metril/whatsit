"""Checks must turn every odd or hostile response into a TestResult, never an exception."""

import asyncio
import gzip
import json
import threading
import time

import httpx
import pytest
import respx

from whatsit import oidc, services
from whatsit.services import ai, homebox, labelmaker, paperless
from whatsit.settings import SettingsValues

HB, PL, LM = "https://hb.example.com", "https://pl.example.com", "https://lm.example.com"
OL, CP = "https://ollama.example.com", "https://compat.example.com/v1"

VALUES = SettingsValues(
    anthropic_key="k", openai_key="k", gemini_key="k", ollama_url=OL, compat_url=CP, compat_key="k"
)
URLS = {
    "homebox": f"{HB}/api/v1/status",
    "paperless": f"{PL}/api/ui_settings/",
    "labelmaker": f"{LM}/api/v1/label-types",
    "anthropic": "https://api.anthropic.com/v1/models",
    "openai": "https://api.openai.com/v1/models",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "ollama": f"{OL}/api/tags",
    "openai_compat": f"{CP}/models",
}


async def run(service, values=VALUES, token="tok"):
    match service:
        case "homebox":
            return await homebox.check(HB, token)
        case "paperless":
            return await paperless.check(PL, token)
        case "labelmaker":
            return await labelmaker.check(LM, token)
        case _:
            return await ai.check(service, values)


@pytest.fixture
def mock():
    with respx.mock(assert_all_called=False) as m:
        yield m


ALL = list(URLS)


@pytest.mark.parametrize("service", ALL)
async def test_deeply_nested_json_is_a_result_not_a_500(mock, service):
    mock.get(URLS[service]).mock(return_value=httpx.Response(200, content=b"[" * 400_000))
    r = await run(service)
    assert not r.ok and r.message


@pytest.mark.parametrize("service", ALL)
@pytest.mark.parametrize("body", [None, 5, "x", [], {}, {"error": {"message": "x"}}, [1, 2]])
async def test_json_of_the_wrong_kind_is_not_a_connection(mock, service, body):
    if service == "gemini" and body == {}:
        pytest.skip("Gemini omits an empty list, so {} is a real empty answer")
    mock.get(URLS[service]).mock(return_value=httpx.Response(200, json=body))
    r = await run(service)
    assert not r.ok and "did not look like" in r.message


@pytest.mark.parametrize(
    ("service", "body"),
    [
        ("gemini", {"models": 5}),
        (
            "gemini",
            {"models": [{"name": "models/a", "supportedGenerationMethods": "generateContent"}]},
        ),
        ("gemini", {"models": [5, None, {"name": 3}]}),
        ("ollama", {"models": 5}),
        ("ollama", {"models": [{"name": "a", "capabilities": "completion"}, 7]}),
        ("openai", {"data": 5}),
        ("anthropic", {"data": {"a": 1}}),
        ("labelmaker", [{"title": "no type"}]),
        ("labelmaker", []),
    ],
)
async def test_wrong_container_types_do_not_crash(mock, service, body):
    mock.get(URLS[service]).mock(return_value=httpx.Response(200, json=body))
    r = await run(service)
    assert isinstance(r.ok, bool) and r.message
    if service in ("labelmaker",) or body in ({"models": 5}, {"data": 5}):
        assert not r.ok


async def test_genuinely_empty_lists_say_so(mock):
    for service, body in (
        ("openai", {"data": []}),
        ("anthropic", {"data": [], "has_more": False}),
        ("ollama", {"models": []}),
        ("gemini", {}),
        ("openai_compat", {"data": []}),
    ):
        mock.get(URLS[service]).mock(return_value=httpx.Response(200, json=body))
        r = await run(service)
        assert r.ok and r.models == [] and "no models" in r.message, service


@pytest.mark.parametrize("digits", [5000, 40])
async def test_homebox_huge_version_numbers_are_unreadable_not_a_crash(mock, digits):
    version = "1" * digits + ".2.3"
    mock.get(URLS["homebox"]).mock(
        return_value=httpx.Response(200, json={"build": {"version": version}})
    )
    r = await run("homebox")
    assert not r.ok and "version" in r.message.lower()


@pytest.mark.parametrize("service", ALL)
async def test_non_ascii_token_is_a_result(mock, service):
    for url in URLS.values():
        mock.get(url).mock(return_value=httpx.Response(200, json={}))
    values = SettingsValues(
        anthropic_key="k’", openai_key="k’", gemini_key="k’",
        ollama_url=OL, compat_url=CP, compat_key="k’",
    )  # fmt: skip
    r = await run(service, values, token="to’k")
    if service == "ollama":  # sends no credential at all
        return
    assert not r.ok and "’" not in r.message


@pytest.mark.parametrize("bad", ["http://exa’mple.com", "http://[v1.a]", "http://xn--a"])
async def test_unusable_saved_addresses_are_a_result(bad):
    results = [
        await homebox.check(bad, "t"),
        await paperless.check(bad, "t"),
        await labelmaker.check(bad, "t"),
        await ai.check("ollama", SettingsValues(ollama_url=bad)),
        await ai.check("openai_compat", SettingsValues(compat_url=bad)),
    ]
    for r in results:
        assert not r.ok and r.message and bad not in r.message


async def test_compressed_body_is_refused_not_inflated(mock):
    bomb = gzip.compress(gzip.compress(b"0" * 12_000_000))
    route = mock.get(URLS["homebox"]).mock(
        return_value=httpx.Response(
            200,
            content=bomb,
            headers={"content-encoding": "gzip, gzip", "content-type": "application/json"},
        )
    )
    start = time.monotonic()
    r = await run("homebox")
    assert not r.ok and "compressed" in r.message.lower()
    assert time.monotonic() - start < 2
    assert route.calls.last.request.headers["accept-encoding"] == "identity"


async def test_raw_bytes_are_what_the_cap_counts(mock):
    mock.get(URLS["homebox"]).mock(
        return_value=httpx.Response(
            200, content=gzip.compress(b"x" * 10), headers={"content-encoding": "gzip"}
        )
    )
    assert "compressed" in (await run("homebox")).message.lower()


async def test_gemini_invalid_key_is_a_400_with_a_reason(mock):
    body = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key. sekret-in-body",
            "status": "INVALID_ARGUMENT",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "API_KEY_INVALID",
                    "domain": "googleapis.com",
                    "metadata": {"service": "generativelanguage.googleapis.com"},
                },
                {"@type": "type.googleapis.com/google.rpc.LocalizedMessage", "locale": "en-US",
                 "message": "API key not valid. Please pass a valid API key."},
            ],
        }
    }  # fmt: skip
    mock.get(URLS["gemini"]).mock(return_value=httpx.Response(400, json=body))
    r = await run("gemini")
    assert not r.ok and "rejected" in r.message.lower() and "sekret" not in r.message
    mock.get(URLS["gemini"]).mock(return_value=httpx.Response(400, json={"error": {"code": 400}}))
    r = await run("gemini")
    assert not r.ok and "rejected" not in r.message.lower()


# --- one deadline, real sockets --------------------------------------------------------------


async def test_slow_drip_server_hits_the_deadline(serve, monkeypatch):
    monkeypatch.setattr("whatsit.services.TIMEOUT_S", 0.5)

    async def drip(writer, path):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n[")
        for _ in range(100):  # each gap is shorter than the per-read timeout
            await writer.drain()
            await asyncio.sleep(0.1)
            writer.write(b" ")

    url = await serve(drip)
    start = time.monotonic()
    r = await paperless.check(url, "t")
    assert not r.ok and "timed out" in r.message.lower()
    assert time.monotonic() - start < 3


async def test_one_deadline_covers_every_request_of_a_check(mock, monkeypatch):
    monkeypatch.setattr("whatsit.services.TIMEOUT_S", 0.5)

    async def slow(request):
        await asyncio.sleep(0.3)
        return httpx.Response(200, json={"build": {"version": "0.27.1"}})

    mock.get(URLS["homebox"]).mock(side_effect=slow)
    mock.get(f"{HB}/api/v1/users/self").mock(side_effect=slow)  # two 0.3 s answers
    r = await run("homebox")
    assert not r.ok and "timed out" in r.message.lower()


async def test_proxy_variables_do_not_reroute_checks(serve, monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")  # nothing listens there

    async def answer(writer, path):
        body = json.dumps({"user": {"username": "sam"}}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )  # fmt: skip

    url = await serve(answer)
    r = await paperless.check(url, "t")
    assert r.ok and r.account == "sam"


async def test_oidc_client_ignores_proxy_variables(serve, monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")

    async def answer(writer, path):
        body = json.dumps({"issuer": "x", "authorization_endpoint": "x"}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )  # fmt: skip

    url = await serve(answer)
    client = oidc.build_client(url, "id", "secret")
    meta = await client.load_server_metadata()
    assert meta["issuer"] == "x"


# --- fix round 2 -----------------------------------------------------------------------------

SURROGATE = b'"\\ud800"'  # JSON text that decodes to a lone surrogate


def _json_with(value: bytes, *, key: bool = False) -> bytes:
    return b"{" + value + b": 1}" if key else value


@pytest.fixture
async def routes(make_client):
    """A signed-in admin whose homebox, paperless, ollama and compat servers are all set."""
    from conftest import login_as, set_oidc_active

    app, c = await make_client()
    await set_oidc_active(app)
    await app.state.settings.update(
        {
            "homebox_url": HB,
            "paperless_url": PL,
            "ollama_url": OL,
            "compat_url": CP,
            "openai_key": "k",
        }  # fmt: skip
    )
    await login_as(c, admin=True)
    return app, c


def _hb(version=b'"0.27.1"', name=b'"Alex"'):
    return (
        b'{"build": {"version": ' + version + b"}}",
        b'{"item": {"name": ' + name + b"}}",
    )


@pytest.mark.parametrize("where", ["value", "key"])
async def test_surrogates_from_a_server_are_the_wrong_server_not_a_500(routes, mock, where):
    app, c = routes
    bad = SURROGATE if where == "value" else b'"\\udc00x"'

    def body(inner: bytes) -> bytes:
        return inner if where == "value" else b'{"extra": 1, ' + bad + b": 1, " + inner[1:]

    status, me = _hb(name=bad) if where == "value" else _hb()
    mock.get(f"{HB}/api/v1/status").mock(return_value=httpx.Response(200, content=body(status)))
    mock.get(f"{HB}/api/v1/users/self").mock(return_value=httpx.Response(200, content=body(me)))
    r = await c.put("/api/v1/me/connections/homebox", json={"token": "t"})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert (await c.get("/api/v1/me/connections")).json()["homebox"]["connected"] is False

    pl = (
        b'{"user": {"username": ' + bad + b"}}"
        if where == "value"
        else body(b'{"user": {"username": "sam"}}')
    )
    mock.get(f"{PL}/api/ui_settings/").mock(return_value=httpx.Response(200, content=pl))
    r = await c.put("/api/v1/me/connections/paperless", json={"token": "t"})
    assert r.status_code == 200 and r.json()["ok"] is False

    mock.get(f"{OL}/api/tags").mock(
        return_value=httpx.Response(200, content=body(b'{"models": [{"name": ' + bad + b"}]}"))
    )
    mock.get(f"{CP}/models").mock(
        return_value=httpx.Response(200, content=body(b'{"data": [{"id": ' + bad + b"}]}"))
    )
    for service in ("ollama", "openai_compat"):
        r = await c.post(f"/api/v1/settings/test/{service}")
        assert r.status_code == 200 and r.json()["ok"] is False, service
        assert "did not look like" in r.json()["message"]


async def test_compat_accepts_a_bare_array_of_models(mock):
    mock.get(URLS["openai_compat"]).mock(
        return_value=httpx.Response(200, json=[{"id": "b"}, {"id": "a", "extra": 1}])
    )
    r = await run("openai_compat")
    assert r.ok and r.models == ["a", "b"]
    for bad in ([], [1], [{"name": "x"}], [{"id": 3}]):
        mock.get(URLS["openai_compat"]).mock(return_value=httpx.Response(200, json=bad))
        assert "did not look like" in (await run("openai_compat")).message, bad
    mock.get(URLS["openai"]).mock(return_value=httpx.Response(200, json=[{"id": "a"}]))
    assert not (await run("openai")).ok  # only compat servers may answer with a bare array


async def test_gemini_ignores_extra_top_level_keys_but_not_errors(mock):
    page = {"models": [{"name": "models/g", "supportedGenerationMethods": ["generateContent"]}],
            "someNewField": 1}  # fmt: skip
    mock.get(URLS["gemini"]).mock(return_value=httpx.Response(200, json=page))
    r = await run("gemini")
    assert r.ok and r.models == ["g"]
    for bad in ({"error": {"code": 1}}, {"models": [], "error": 1}, {"models": "x"}):
        mock.get(URLS["gemini"]).mock(return_value=httpx.Response(200, json=bad))
        assert not (await run("gemini")).ok, bad


async def test_ai_model_lists_may_be_5_mb_but_other_answers_stay_at_1_mb(mock):
    data = [{"id": f"model-{i:06d}"} for i in range(60_000)]
    big = json.dumps({"data": data}).encode()
    assert 1_100_000 < len(big) < 5_000_000
    mock.get(URLS["openai"]).mock(return_value=httpx.Response(200, content=big))
    r = await run("openai")
    assert r.ok and len(r.models) == 60_000
    mock.get(URLS["paperless"]).mock(return_value=httpx.Response(200, content=big))
    assert "too large" in (await run("paperless")).message
    mock.get(URLS["openai"]).mock(return_value=httpx.Response(200, content=b" " * 5_100_000))
    assert "too large" in (await run("openai")).message


async def test_parsing_a_5_mb_list_runs_off_the_event_loop_thread(mock, monkeypatch):
    # Which thread does the work is deterministic; how long it takes is not.
    data = [{"id": f"m-{i:07d}", "x": "y" * 20} for i in range(95_000)]
    big = json.dumps({"data": data}).encode()
    assert 4_000_000 < len(big) < 5_000_000
    mock.get(URLS["openai"]).mock(return_value=httpx.Response(200, content=big))
    threads = []
    real = services._parse

    def spy(body):
        threads.append(threading.get_ident())
        return real(body)

    monkeypatch.setattr(services, "_parse", spy)
    r = await run("openai")
    assert r.ok and len(r.models) == 95_000
    assert threads and threads != [threading.get_ident()]
    assert threading.get_ident() not in threads
