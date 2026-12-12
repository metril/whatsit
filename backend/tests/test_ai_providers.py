import asyncio
import logging

import httpx
import pytest
import respx
from fake_ai import (
    CLAUDE,
    COMPAT,
    GOOD,
    HANG,
    HOSTILE,
    OLLAMA,
    SECRET,
    SPECS,
    FakeAi,
    Resp,
    down,
    err,
)

from whatsit import services
from whatsit.ai import AiError, AiImage, Prompt, provider_for
from whatsit.ai.providers.claude import Claude
from whatsit.settings import SettingsValues

IDS = list(SPECS)
LABEL = "Photo 1, 100 x 50 pixels:"
IMAGE = AiImage(b"jpeg", 100, 50, LABEL)
PROMPT = Prompt("Look. {box_rule}", "What is this?")
SCHEMA = {"type": "object"}
PIXELS = (
    "[left, top, right, bottom] around the thing, in pixels of that photo. "
    "Its size is given before the photo."
)
YX = "[ymin, xmin, ymax, xmax] around the thing, scaled 0 to 1000."


@pytest.fixture
def fake(monkeypatch):
    f = FakeAi()
    monkeypatch.setattr(services, "exchange", f.exchange)
    return f


async def ask(provider, images=None):
    return await provider.call(PROMPT, [IMAGE] if images is None else images, SCHEMA, 500)


async def failure(provider) -> AiError:
    with pytest.raises(AiError) as caught:
        await ask(provider)
    return caught.value


# --- the whole request -----------------------------------------------------------------------

DATA_URL = "data:image/jpeg;base64,anBlZw=="
SHAPES = {
    "anthropic": (
        {"x-api-key": SECRET, "anthropic-version": "2026-10-21"},
        {
            "model": "claude-opus-4-7",
            "max_tokens": 500,
            "system": f"Look. {PIXELS}",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": LABEL},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": "anBlZw==",
                            },
                            "transformations": {"oversized_image": "error"},
                        },
                        {"type": "text", "text": "What is this?"},
                    ],
                }
            ],
            "output_config": {
                "format": {"type": "json_schema", "schema": {"type": "object"}},
                "effort": "low",
            },
        },
    ),
    "openai": (
        {"Authorization": f"Bearer {SECRET}"},
        {
            "model": "gpt-5.4",
            "store": False,
            "instructions": f"Look. {PIXELS}",
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": LABEL},
                        {"type": "input_image", "image_url": DATA_URL, "detail": "original"},
                        {"type": "input_text", "text": "What is this?"},
                    ],
                }
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "result",
                    "strict": True,
                    "schema": {"type": "object"},
                }
            },
            "max_output_tokens": 500,
            "reasoning": {"effort": "low"},
        },
    ),
    "gemini": (
        {"x-goog-api-key": SECRET, "Api-Revision": "2026-05-20"},
        {
            "model": "gemini-3-pro",
            "system_instruction": f"Look. {YX}",
            "input": [
                {"type": "text", "text": LABEL},
                {
                    "type": "image",
                    "data": "anBlZw==",
                    "mime_type": "image/jpeg",
                    "resolution": "high",
                },
                {"type": "text", "text": "What is this?"},
            ],
            "response_format": {
                "type": "text",
                "mime_type": "application/json",
                "schema": {"type": "object"},
            },
            "generation_config": {"max_output_tokens": 500, "thinking_level": "low"},
            "store": False,
        },
    ),
    "ollama": (
        {},
        {
            "model": "llava",
            "stream": False,
            "messages": [
                {"role": "system", "content": "Look. always []."},
                {"role": "user", "content": LABEL, "images": ["anBlZw=="]},
                {"role": "user", "content": "What is this?"},
            ],
            "format": {"type": "object"},
            "options": {"num_predict": 500, "num_ctx": 16384},
            "think": False,
        },
    ),
    "openai_compat": (
        {"Authorization": f"Bearer {SECRET}"},
        {
            "model": "local-model",
            "messages": [
                {"role": "system", "content": f"Look. {PIXELS}"},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": LABEL},
                        {"type": "image_url", "image_url": {"url": DATA_URL}},
                        {"type": "text", "text": "What is this?"},
                    ],
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "result", "strict": True, "schema": {"type": "object"}},
            },
            "max_tokens": 500,
        },
    ),
}


@pytest.mark.parametrize("pid", IDS)
async def test_request_shape(fake, pid):
    spec = SPECS[pid]
    spec.install(fake)
    await ask(spec.provider())
    (call,) = fake.to("POST", spec.url)
    headers, body = SHAPES[pid]
    assert call.headers == headers
    assert call.json == body


@pytest.mark.parametrize("pid", IDS)
async def test_two_photos_go_label_image_label_image_then_tags(fake, pid):
    import base64
    import json

    spec = SPECS[pid]
    spec.install(fake)
    images = [AiImage(b"first", 10, 10, "Photo 1, 10 x 10 pixels:"),
              AiImage(b"second", 20, 5, "Photo 2, 20 x 5 pixels:")]  # fmt: skip
    await ask(spec.provider(), images)
    text = json.dumps(fake.to("POST", spec.url)[0].json)
    order = ["Photo 1,", base64.b64encode(b"first").decode(), "Photo 2,",
             base64.b64encode(b"second").decode(), "What is this?"]  # fmt: skip
    at = [text.index(x) for x in order]
    assert at == sorted(at) and len(set(at)) == 5


def keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from keys(v)


@pytest.mark.parametrize("pid", IDS)
async def test_no_sampling_settings_sent(fake, pid):
    spec = SPECS[pid]
    spec.install(fake)
    await ask(spec.provider())
    sent = {k for c in fake.calls for k in keys(c.json)}
    assert not sent & {"temperature", "top_p", "top_k", "topP", "topK"}


# --- replies ---------------------------------------------------------------------------------


@pytest.mark.parametrize("pid", IDS)
async def test_reads_answer_and_tokens(fake, pid):
    spec = SPECS[pid]
    spec.install(fake, spec.ok(GOOD, 115, 20))
    reply = await ask(spec.provider())
    assert (reply.text, reply.input_tokens, reply.output_tokens) == (GOOD, 115, 20)


@pytest.mark.parametrize("pid", IDS)
async def test_hostile_text_is_returned_as_plain_text(fake, pid):
    spec = SPECS[pid]
    spec.install(fake, spec.ok(HOSTILE, 5, 5))
    assert (await ask(spec.provider())).text == HOSTILE


@pytest.mark.parametrize("pid", IDS)
async def test_unusable_replies(fake, pid):
    spec = SPECS[pid]
    for bad in (Resp(200, b"not json"), Resp(200, [1, 2]), Resp(200, {"unknown": True})):
        spec.install(fake, bad)
        assert (await failure(spec.provider())).kind == "invalid_response"


@pytest.mark.parametrize("pid", [p for p in IDS if SPECS[p].refusals])
async def test_refusal(fake, pid):
    spec = SPECS[pid]
    for refusal in spec.refusals:
        spec.install(fake, refusal)
        assert (await failure(spec.provider())).kind == "refusal"


@pytest.mark.parametrize("pid", IDS)
async def test_cut_off(fake, pid):
    spec = SPECS[pid]
    for cut in spec.cuts:
        spec.install(fake, cut)
        e = await failure(spec.provider())
        assert (e.kind, e.tokens) == ("truncated", spec.cut_tokens)


GENERIC = [
    (Resp(401, {}), "auth"),
    (Resp(403, {}), "auth"),
    (Resp(404, {}), "unsupported"),
    (Resp(408, {}), "connection"),
    (Resp(409, {}), "connection"),
    (Resp(500, {}), "connection"),
    (Resp(503, b"<html>"), "connection"),
    (Resp(529, {}), "connection"),
    (Resp(429, {}), "rate_limit"),
    (Resp(400, {"error": {"message": "bad"}}), "rejected"),
    (Resp(413, {}), "rejected"),
    (Resp(422, {}), "rejected"),
]


@pytest.mark.parametrize("pid", IDS)
async def test_error_kinds(fake, pid):
    spec = SPECS[pid]
    rows = GENERIC + [(r, "credit") for r in spec.credits] + [(r, "auth") for r in spec.auths]
    for resp, kind in rows:
        spec.install(fake, resp)
        e = await failure(spec.provider())
        assert e.kind == kind, (resp.status, resp.body)
        assert e.sent is True


@pytest.mark.parametrize("pid", IDS)
async def test_rate_limit_carries_retry_after(fake, pid):
    spec = SPECS[pid]
    spec.install(fake, Resp(429, {}, {"Retry-After": "7"}))
    assert (await failure(spec.provider())).retry_after == 7.0
    spec.install(fake, Resp(429, {}, {"Retry-After": "soon"}))
    assert (await failure(spec.provider())).retry_after is None


@pytest.mark.parametrize("pid", IDS)
async def test_nothing_sent_is_known(fake, pid):
    spec = SPECS[pid]
    spec.install(fake, down(False))
    e = await failure(spec.provider())
    assert (e.kind, e.sent) == ("connection", False)


@pytest.mark.parametrize("pid", IDS)
async def test_key_never_in_errors_or_logs(fake, caplog, pid):
    caplog.set_level(logging.DEBUG)
    spec = SPECS[pid]
    echoed = err(401, message=f"Incorrect API key provided: {SECRET}", code=SECRET)
    for reply in (echoed, Resp(500, f"{SECRET}".encode()), Resp(200, {"echo": SECRET}), down()):
        spec.install(fake, reply)
        e = await failure(spec.provider())
        assert SECRET not in str(e) + repr(e) + repr(e.__cause__) + repr(e.__context__)
    spec.install(fake)
    await ask(spec.provider())
    assert SECRET not in caplog.text


@pytest.mark.parametrize("pid", IDS)
async def test_hang_ends_at_deadline(fake, pid):
    spec = SPECS[pid]
    spec.install(fake, HANG)
    provider = spec.provider()
    provider.timeout_s = 0  # the clock is the deadline itself: nothing really waits
    e = await asyncio.wait_for(failure(provider), 5)  # fails, not hangs, without a deadline
    assert (e.kind, e.sent) == ("connection", True)


@respx.mock
async def test_real_connection_error_has_no_key(caplog):
    caplog.set_level(logging.DEBUG)
    respx.post(f"{COMPAT}/chat/completions").mock(side_effect=httpx.ConnectError(SECRET))
    e = await failure(SPECS["openai_compat"].provider())
    assert (e.kind, e.sent) == ("connection", False)
    assert SECRET not in str(e) + caplog.text


# --- one provider's own rules ----------------------------------------------------------------


def test_claude_fit_matches_docs():
    new, old = Claude("claude-opus-4-7"), Claude("claude-sonnet-4-5-20250929")
    assert new.fit(3840, 2160) == (2576, 1449)
    assert new.image_tokens(2576, 1449) == 4784
    assert old.fit(3840, 2160) == (1456, 819)
    assert old.image_tokens(1456, 819) <= 1568
    assert new.fit(800, 600) == (800, 600)  # never enlarged
    assert Claude("claude-3-5-sonnet-20241022").limits() == (1568, 1568)
    assert Claude("claude-sonnet-4-20250514").limits() == (1568, 1568)
    assert Claude("claude-opus-4-7-20261001").limits() == (2576, 4784)


async def test_claude_asks_what_the_model_supports_once(fake):
    spec = SPECS["anthropic"]
    spec.install(fake)
    await ask(spec.provider())
    await ask(spec.provider())
    assert len(fake.to("GET", "https://api.anthropic.com/v1/models/claude-opus-4-7")) == 1
    assert fake.calls[0].headers["x-api-key"] == SECRET


async def test_claude_leaves_effort_out_when_unsupported(fake):
    spec = SPECS["anthropic"]
    caps = {"image_input": {"supported": True}, "structured_outputs": {"supported": True}}
    fake.on(
        "GET", spec.pre[0][1], Resp(200, {"capabilities": caps | {"effort": {"supported": False}}})
    )
    fake.on("POST", CLAUDE, spec.ok(GOOD, 5, 5))
    await ask(spec.provider())
    assert "effort" not in fake.to("POST", CLAUDE)[0].json["output_config"]


@pytest.mark.parametrize("pid", ["anthropic", "ollama"])
async def test_model_without_vision_is_unsupported(fake, pid):
    spec = SPECS[pid]
    method, url, _ = spec.pre[0]
    if pid == "anthropic":
        body = {"capabilities": {"image_input": {"supported": False}}}
    else:
        body = {"capabilities": ["completion"]}
    fake.on(method, url, Resp(200, body))
    fake.on("POST", spec.url, spec.ok(GOOD, 1, 1))
    e = await failure(spec.provider())
    assert e.kind == "unsupported"
    assert not fake.to("POST", spec.url)


async def test_ollama_cloud_is_unsupported(fake):
    from whatsit.ai import Ollama

    SPECS["ollama"].install(fake)
    e = await failure(Ollama("gpt-oss:120b-cloud", url=OLLAMA))
    assert (e.kind, e.sent) == ("unsupported", False)
    assert not fake.calls


async def test_ollama_sets_context_size(fake):
    SPECS["ollama"].install(fake)
    await ask(SPECS["ollama"].provider())
    assert fake.to("POST", f"{OLLAMA}/api/chat")[0].json["options"]["num_ctx"] == 16384


async def test_ollama_leaves_think_out_when_not_listed(fake):
    spec = SPECS["ollama"]
    fake.on("POST", f"{OLLAMA}/api/show", Resp(200, {"capabilities": ["completion", "vision"]}))
    fake.on("POST", spec.url, spec.ok(GOOD, 1, 1))
    await ask(spec.provider())
    assert "think" not in fake.to("POST", spec.url)[0].json


async def test_gemini_counts_thoughts(fake):
    spec = SPECS["gemini"]
    body = {
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": GOOD}]}],
        "usage": {"total_input_tokens": 100, "total_output_tokens": 30, "total_thought_tokens": 70},
    }
    spec.install(fake, Resp(200, body))
    reply = await ask(spec.provider())
    assert (reply.input_tokens, reply.output_tokens) == (100, 100)


async def test_compat_falls_back_to_json_object_once(fake):
    spec = SPECS["openai_compat"]
    fake.on("POST", spec.url, Resp(400, {"error": {}}), spec.ok(GOOD, 5, 5))
    assert (await ask(spec.provider())).text == GOOD
    first, second = (c.json for c in fake.to("POST", spec.url))
    assert first["response_format"]["type"] == "json_schema"
    assert second["response_format"] == {"type": "json_object"}
    assert '"type": "object"' in second["messages"][0]["content"]
    # remembered for this address and model: the next call goes straight to json_object
    await ask(spec.provider())
    third = fake.to("POST", spec.url)[2].json
    assert third["response_format"] == {"type": "json_object"}
    assert len(fake.to("POST", spec.url)) == 3


async def test_compat_fallback_is_not_repeated(fake):
    spec = SPECS["openai_compat"]
    spec.install(fake, Resp(422, {}))
    assert (await failure(spec.provider())).kind == "rejected"
    assert len(fake.to("POST", spec.url)) == 2


async def test_compat_other_errors_are_not_retried(fake):
    spec = SPECS["openai_compat"]
    spec.install(fake, Resp(401, {}))
    assert (await failure(spec.provider())).kind == "auth"
    assert len(fake.to("POST", spec.url)) == 1


async def test_compat_without_a_key_sends_no_authorization(fake):
    spec = SPECS["openai_compat"]
    spec.install(fake)
    from whatsit.ai import Compat

    await ask(Compat("local-model", None, COMPAT + "/"))
    assert fake.to("POST", spec.url)[0].headers == {}


def test_openai_details_and_reservations():
    from whatsit.ai import OpenAI

    assert OpenAI("gpt-5.4").fit(4000, 3000) == (2048, 1536)
    assert OpenAI("gpt-5.4").fit(800, 600) == (800, 600)
    assert OpenAI("gpt-5.4").image_tokens(2048, 1152) == 2765  # 64 * 36 * 1.2, rounded up
    assert OpenAI("gpt-4o").image_tokens(2048, 1152) == 85 + 170 * 6


async def test_openai_older_models_get_high_detail_and_no_reasoning(fake):
    from whatsit.ai import OpenAI

    spec = SPECS["openai"]
    spec.install(fake)
    await ask(OpenAI("gpt-4.1", SECRET))
    body = fake.to("POST", spec.url)[0].json
    assert body["input"][0]["content"][1]["detail"] == "high"
    assert "reasoning" not in body


def test_other_sizes():
    assert SPECS["gemini"].provider().fit(4000, 2000) == (2048, 1024)
    assert SPECS["gemini"].provider().image_tokens(10, 10) == 1120
    assert SPECS["ollama"].provider().fit(4000, 2000) == (1536, 768)
    assert SPECS["ollama"].provider().image_tokens(2000, 2000) == 0


def test_limits_per_provider():
    got = {i: (SPECS[i].provider().at_once, SPECS[i].provider().timeout_s) for i in IDS}
    assert got == {
        "anthropic": (3, 120),
        "openai": (3, 120),
        "gemini": (3, 120),
        "ollama": (1, 600),
        "openai_compat": (1, 600),
    }
    styles = {i: SPECS[i].provider().box_style for i in IDS}
    assert styles["gemini"] == "yx1000" and styles["ollama"] == "none"
    assert styles["anthropic"] == styles["openai"] == styles["openai_compat"] == "pixels"


# --- choosing --------------------------------------------------------------------------------


def values(**kw) -> SettingsValues:
    return SettingsValues(**kw)


def test_provider_for():
    assert provider_for(values()) is None
    assert provider_for(values(ai_provider="anthropic", ai_model="m")) is None  # no key
    assert provider_for(values(ai_provider="anthropic", anthropic_key="k")) is None  # no model
    assert provider_for(values(ai_provider="ollama", ai_model="m")) is None  # no address
    assert provider_for(values(ai_provider="openai_compat", ai_model="m")) is None
    for service, extra, name in [
        ("anthropic", {"anthropic_key": "k"}, "anthropic"),
        ("openai", {"openai_key": "k"}, "openai"),
        ("gemini", {"gemini_key": "k"}, "gemini"),
        ("ollama", {"ollama_url": "http://o.example.com"}, "ollama"),
        ("openai_compat", {"compat_url": "http://c.example.com/v1"}, "openai_compat"),
    ]:
        p = provider_for(values(ai_provider=service, ai_model="m", **extra))
        assert p is not None and (p.name, p.model) == (name, "m")


def test_openai_reserves_only_for_listed_models():
    from whatsit.ai import OpenAI

    def each(model):  # 1024 px is 32 x 32 patches
        return OpenAI(model).image_tokens(1024, 1024)

    for listed in ("gpt-5.2", "gpt-5.4", "gpt-5.4-mini", "gpt-5.5", "gpt-5-mini"):
        assert each(listed) == 1229, listed
    assert each("gpt-5.2-2026-01-02") == 1229 and each("gpt-5.4-mini-20261201") == 1229
    assert each("gpt-5-nano") == 1536
    for unlisted in ("gpt-5.4-pro", "gpt-5.2-codex", "gpt-5.5-chat-latest", "gpt-5.6-x"):
        assert each(unlisted) >= 2560, unlisted


# Documented cost of a square picture (after OpenAI's own resize), per model.
DOCUMENTED = {
    "gpt-4o": lambda t: 85 + 170 * t,
    "gpt-4.1": lambda t: 85 + 170 * t,
    "gpt-5": lambda t: 70 + 140 * t,
    "gpt-5.1": lambda t: 70 + 140 * t,
    "gpt-4o-mini": lambda t: 2833 + 5667 * t,
    "o1": lambda t: 75 + 150 * t,
    "o3": lambda t: 75 + 150 * t,
}


@pytest.mark.parametrize("side", [512, 1024, 2048])
def test_openai_reserve_is_never_below_documented_cost(side):
    from whatsit.ai import OpenAI
    from whatsit.ai.providers.openai import PER_PATCH

    tile_count = {512: 1, 1024: 4, 2048: 4}[side]  # the short side is brought to 768 first
    patches = -((-side // 32) ** 2)
    for model, cost in DOCUMENTED.items():
        assert OpenAI(model).image_tokens(side, side) >= cost(tile_count), model
    for model, per in PER_PATCH.items():
        assert OpenAI(model).image_tokens(side, side) >= patches * per, model
    for unknown in ("gpt-7", "gpt-4o-2025-01-01x", "mystery"):
        assert OpenAI(unknown).image_tokens(side, side) >= DOCUMENTED["gpt-4o-mini"](tile_count)


def test_openai_reserve_covers_wide_pictures():
    from whatsit.ai import OpenAI

    # 2048 x 1152 becomes 1365 x 768: 3 x 2 tiles
    assert OpenAI("gpt-4o-mini").image_tokens(2048, 1152) == 2833 + 5667 * 6
    assert OpenAI("brand-new").image_tokens(2048, 1152) >= 2833 + 5667 * 6


def test_claude_limits_for_named_model_lines():
    for model in ("claude-fable-5", "claude-mythos-5-20261101", "claude-opus-4-8"):
        assert Claude(model).limits() == (2576, 4784), model
    assert Claude("claude-haiku-4-5").limits() == (1568, 1568)


async def test_claude_effort_needs_the_low_level_too(fake):
    spec = SPECS["anthropic"]
    caps = {
        "image_input": {"supported": True},
        "structured_outputs": {"supported": True},
        "effort": {"supported": True, "low": {"supported": False}},
    }
    fake.on("GET", spec.pre[0][1], Resp(200, {"capabilities": caps}))
    fake.on("POST", CLAUDE, spec.ok(GOOD, 5, 5))
    await ask(spec.provider())
    assert "effort" not in fake.to("POST", CLAUDE)[0].json["output_config"]


async def test_gemini_jailbreak_is_a_refusal(fake):
    spec = SPECS["gemini"]
    spec.install(fake, err(400, code="jailbreak"))
    assert (await failure(spec.provider())).kind == "refusal"


async def test_gemini_reads_only_model_output_text(fake):
    spec = SPECS["gemini"]
    answer = [{"type": "text", "text": '{"a":'}, {"type": "text", "text": "1}"}]
    steps = [
        {"type": "user_input", "content": [{"type": "text", "text": "echo"}]},
        {"type": "thought", "content": [{"type": "text", "text": "hmm"}]},
        {"type": "model_output", "content": answer},
    ]
    spec.install(fake, Resp(200, {"status": "completed", "steps": steps}))
    assert (await ask(spec.provider())).text == '{"a":1}'


async def test_httpx_error_is_not_kept_in_the_chain():
    boom = httpx.ConnectError(SECRET, request=httpx.Request("GET", "http://x.example.com"))
    with respx.mock:
        respx.post(f"{COMPAT}/chat/completions").mock(side_effect=boom)
        e = await failure(SPECS["openai_compat"].provider())
    link, seen = e, []
    while link is not None:
        seen.append(link)
        link = link.__cause__ or link.__context__
    assert not any(isinstance(x, httpx.HTTPError) for x in seen)
