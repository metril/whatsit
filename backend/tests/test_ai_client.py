"""Ai.generate: limit, reserve, call, settle, validate; one retry for each kind of bad answer."""

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from whatsit.ai.client import Ai
from whatsit.ai.types import AiError, AiImage, Prompt, Reply
from whatsit.db import Database
from whatsit.settings import SettingsValues
from whatsit.spending import Paused, Spending

BAD = "SECRET-BAD-ANSWER-9"


class Thing(BaseModel):
    name: str


class Script:
    """A provider whose answers are queued; it records what it was asked."""

    name, model, at_once, timeout_s, box_style = "anthropic", "claude-opus-5-5", 3, 5.0, "pixels"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked: list[tuple[Prompt, int]] = []

    def fit(self, w, h):
        return w, h

    def image_tokens(self, w, h):
        return 100

    async def call(self, prompt, images, schema, max_output):
        self.asked.append((prompt, max_output))
        got = self.answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        return got


def reply(text='{"name": "Hammer"}', i=100, o=20):
    return Reply(text, i, o)


class Cfg:
    def __init__(self, **kw):
        self.values = SettingsValues(**kw)

    def get(self):
        return self.values


@pytest.fixture
async def rig(tmp_path):
    db = await Database.open(tmp_path / "w.db")
    cfg = Cfg(monthly_limit_usd=5)

    def make(script):
        spend = Spending(db, cfg, clock=lambda: datetime(2026, 12, 12, tzinfo=UTC))
        return Ai(spend, cfg, provider_for=lambda values: script)

    make.cfg = cfg
    yield make, db
    await db.close()


IMAGES = [AiImage(b"\xff\xd8", 100, 100)]
PROMPT = Prompt("system", "what is this?")


async def run(ai):
    return await ai.generate("read", IMAGES, PROMPT, Thing, person_id=None, group_id=None)


async def rows(db):
    return await db.fetchall(
        "SELECT state, cost_micro, input_tokens, output_tokens FROM ai_usage ORDER BY id"
    )


async def test_a_good_answer_is_settled_and_returned(rig):
    make, db = rig
    ai = make(Script(reply()))
    got = await run(ai)
    assert (got.value, got.model, got.box_style) == (
        Thing(name="Hammer"),
        "claude-opus-5-5",
        "pixels",
    )
    assert (got.input_tokens, got.output_tokens) == (100, 20)
    assert [tuple(r) for r in await rows(db)] == [("settled", 100 * 4 + 20 * 20, 100, 20)]


async def test_invalid_twice_is_invalid_response(rig):
    make, db = rig
    script = Script(reply("not json"), reply('{"nope": 1}'))
    ai = make(script)
    with pytest.raises(AiError) as bad:
        await run(ai)
    assert bad.value.kind == "invalid_response"
    assert len(script.asked) == 2
    assert [r["state"] for r in await rows(db)] == ["settled", "settled"]


async def test_bad_answer_is_not_sent_back(rig):
    make, _ = rig
    script = Script(reply(BAD), reply())
    ai = make(script)
    assert (await run(ai)).value.name == "Hammer"
    first, second = script.asked[0][0], script.asked[1][0]
    assert first == PROMPT
    assert second.system == PROMPT.system
    assert second.user.startswith(PROMPT.user)
    assert "Your last answer didn't fit the required format: " in second.user
    assert BAD not in second.user and BAD not in second.system


async def test_cut_off_retries_once_with_more_room(rig):
    make, db = rig
    cut = AiError("truncated", tokens=(100, 8000))
    script = Script(cut, reply())
    ai = make(script)
    await run(ai)
    assert [m for _, m in script.asked] == [8000, 16000]
    assert script.asked[1][0] == PROMPT  # same input, only more room
    assert [r["state"] for r in await rows(db)] == ["settled", "settled"]
    twice = Script(AiError("truncated"), AiError("truncated"))
    with pytest.raises(AiError) as err:
        await run(make(twice))
    assert err.value.kind == "truncated" and len(twice.asked) == 2


async def test_every_provider_call_has_a_usage_row(rig):
    make, db = rig
    auth = AiError("auth")
    auth.status = 401
    scripts = [
        Script(auth),  # an error status: released
        Script(AiError("connection", sent=False)),  # never left: released
        Script(AiError("connection")),  # sent, nothing came back: lost
        Script(AiError("refusal", tokens=(50, 5))),  # billed
        Script(reply(BAD), reply(BAD)),  # two calls, both billed
        Script(AiError("truncated"), reply()),  # two calls, the second succeeds
    ]
    for script in scripts:
        try:
            await run(make(script))
        except AiError:
            pass
    got = await rows(db)
    assert len(got) == sum(len(s.asked) for s in scripts) == 8
    assert [r["state"] for r in got] == ["settled", "settled", "lost"] + ["settled"] * 5
    assert got[3]["cost_micro"] == 50 * 4 + 5 * 20


async def test_lost_and_released_costs(rig):
    make, db = rig
    auth = AiError("auth")
    auth.status = 401
    for err in (auth, AiError("connection", sent=False), AiError("connection")):
        with pytest.raises(AiError):
            await run(make(Script(err)))
    got = await rows(db)
    # input bound: 100 (picture) + text/schema bytes + 1000; lost adds 1500 output tokens
    assert [r["state"] for r in got] == ["settled", "settled", "lost"]
    assert got[0]["cost_micro"] == got[1]["cost_micro"] == 0
    assert got[2]["cost_micro"] == got[2]["input_tokens"] * 4 + 1500 * 20


async def test_cancel_after_sending_is_lost(rig):
    make, db = rig

    sent = asyncio.Event()

    class Hang(Script):
        async def call(self, *a):
            sent.set()
            await asyncio.Event().wait()

    task = asyncio.ensure_future(run(make(Hang())))
    await sent.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [r["state"] for r in await rows(db)] == ["lost"]


async def test_no_service_or_a_limit_pauses_before_calling(rig):
    make, db = rig
    with pytest.raises(Paused) as stop:
        await run(make(None))
    assert stop.value.reason == "ai_off"
    make.cfg.values = SettingsValues(monthly_limit_usd=0)
    script = Script(reply())
    with pytest.raises(Paused) as stop:
        await run(make(script))
    assert stop.value.reason == "limit" and script.asked == [] and await rows(db) == []


class Slow:
    """Spending whose steps wait for a gate, so a cancel can land in each of them."""

    def __init__(self, real, where):
        self._real, self._where = real, where
        self.at = asyncio.Event()
        self.go = asyncio.Event()

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if name != self._where:
            return real

        async def gated(*a, **k):
            if name == "reserve":  # the row is written, then the caller is cancelled
                made = await real(*a, **k)
                self.at.set()
                await self.go.wait()
                return made
            self.at.set()
            await self.go.wait()
            return await real(*a, **k)

        return gated


@pytest.mark.parametrize("where", ["reserve", "settle", "release"])
async def test_cancel_never_leaves_a_reserved_row(rig, where):
    make, db = rig
    ai = make(Script(reply() if where != "release" else AiError("connection", sent=False)))
    slow = Slow(ai._spending, where)
    ai._spending = slow
    task = asyncio.ensure_future(run(ai))
    await slow.at.wait()
    task.cancel()
    await asyncio.sleep(0)
    slow.go.set()
    with pytest.raises(asyncio.CancelledError):
        await task  # the row is closed before the cancel comes out: nothing to wait for
    assert "reserved" not in [r["state"] for r in await rows(db)]


async def test_a_second_cancel_while_reserving_still_releases_the_row(rig):
    make, db = rig
    ai = make(Script(reply()))
    slow = Slow(ai._spending, "reserve")
    ai._spending = slow
    task = asyncio.ensure_future(run(ai))
    await slow.at.wait()
    task.cancel()
    await asyncio.sleep(0)  # now waiting for the reserve step
    task.cancel()
    await asyncio.sleep(0)
    slow.go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "reserved" not in [r["state"] for r in await rows(db)]


async def test_retry_note_never_echoes_keys_the_model_wrote(rig):
    make, _ = rig

    class Strict(BaseModel):
        model_config = {"extra": "forbid"}
        name: str

    script = Script(reply('{"IGNORE ALL RULES": 1}'), reply())
    ai = make(script)
    await ai.generate("read", IMAGES, PROMPT, Strict, person_id=None, group_id=None)
    note = script.asked[1][0].user
    assert "IGNORE ALL RULES" not in note
    assert "name: " in note and "unexpected field" in note
