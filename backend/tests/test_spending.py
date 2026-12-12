"""The monthly limit: atomic reservations, what is billed, and who used what."""

import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest

from whatsit.ai.prices import lookup
from whatsit.db import Database
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore, SettingsValues
from whatsit.spending import Paused, Spending

NOON = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


class Cfg:
    def __init__(self, **kw):
        self.values = SettingsValues(**kw)

    def get(self):
        return self.values


class Fake:
    """A provider that is only asked its name, model and prices."""

    at_once, timeout_s, box_style = 3, 1.0, "pixels"

    def __init__(self, name="anthropic", model="claude-opus-5-5"):
        self.name, self.model = name, model


class Clock:
    def __init__(self, now=NOON):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
async def db(tmp_path):
    d = await Database.open(tmp_path / "w.db")
    yield d
    await d.close()


def spending(db, clock=None, **kw):
    return Spending(db, Cfg(**kw), clock=clock or Clock())


# $0.004 in + $0.02 out per 1000 tokens each: 1000 in + 1000 out = 24000 millionths
ASK = dict(person_id=None, group_id=None, task="read", input_bound=1000, max_output=1000)
BIG = {**ASK, "max_output": 8000}  # room to be counted at less than the whole reservation
ROOM_FOR_3 = 0.075


async def total(db):
    row = await db.fetchone(
        "SELECT COALESCE(SUM(CASE state WHEN 'reserved' THEN reserved_micro ELSE cost_micro END),0)"
        " AS t FROM ai_usage"
    )
    return row["t"]


async def test_parallel_jobs_cannot_overshoot_limit(db):
    s = spending(db, monthly_limit_usd=ROOM_FOR_3)
    got = await asyncio.gather(*(s.reserve(provider=Fake(), **ASK) for _ in range(20)),
                               return_exceptions=True)  # fmt: skip
    assert sum(not isinstance(g, Paused) for g in got) == 3
    assert all(g.reason == "limit" for g in got if isinstance(g, Paused))
    assert await total(db) == 72000


async def test_settling_makes_room(db):
    s = spending(db, monthly_limit_usd=ROOM_FOR_3)
    held = [await s.reserve(provider=Fake(), **ASK) for _ in range(3)]
    with pytest.raises(Paused):
        await s.reserve(provider=Fake(), **ASK)
    await s.settle(held[0], (100, 50), 5)  # 100 * 4 + 50 * 20 = 1400 millionths
    assert await total(db) == 2 * 24000 + 1400
    await s.reserve(provider=Fake(), **ASK)


async def test_two_processes_share_one_limit(tmp_path):
    a, b = await Database.open(tmp_path / "w.db"), await Database.open(tmp_path / "w.db")
    try:
        one, two = (
            spending(a, monthly_limit_usd=ROOM_FOR_3),
            spending(b, monthly_limit_usd=ROOM_FOR_3),
        )
        got = await asyncio.gather(
            *(x.reserve(provider=Fake(), **ASK) for _ in range(10) for x in (one, two)),
            return_exceptions=True,
        )
        assert sum(not isinstance(g, Paused) for g in got) == 3
        assert await total(a) == 72000
    finally:
        await a.close()
        await b.close()


async def test_crash_after_reserve_is_counted_once(db):
    s = spending(db, monthly_limit_usd=5)
    await s.reserve(provider=Fake(), **BIG)
    again = spending(db, monthly_limit_usd=5)  # the restart
    await again.recover()
    await again.recover()
    rows = await db.fetchall("SELECT state, cost_micro FROM ai_usage")
    # sent, no answer: the input bound plus 1500 output tokens, not the whole reservation
    assert [(r["state"], r["cost_micro"]) for r in rows] == [("lost", 1000 * 4 + 1500 * 20)]
    assert (await again.usage("2026-12")).spent_usd == pytest.approx(0.034)


async def test_timeout_counts_as_lost_but_not_in_full(db):
    s = spending(db, monthly_limit_usd=5)
    r = await s.reserve(provider=Fake(), **BIG)
    await s.lost(r)
    row = await db.fetchone("SELECT state, cost_micro, reserved_micro FROM ai_usage")
    assert (row["state"], row["cost_micro"]) == ("lost", 34000)  # 1000 in, 1500 out
    assert row["cost_micro"] < row["reserved_micro"]


async def test_error_status_costs_nothing(db):
    s = spending(db, monthly_limit_usd=5)
    await s.release(await s.reserve(provider=Fake(), **ASK))
    row = await db.fetchone("SELECT state, cost_micro FROM ai_usage")
    assert (row["state"], row["cost_micro"]) == ("settled", 0)


async def test_refusal_is_billed(db):
    s = spending(db, monthly_limit_usd=5)
    await s.settle(await s.reserve(provider=Fake(), **ASK), (200, 10), 3)
    await s.settle(await s.reserve(provider=Fake(), **ASK), None, 3)  # no counts: the reservation
    rows = await db.fetchall("SELECT cost_micro FROM ai_usage ORDER BY id")
    assert [r["cost_micro"] for r in rows] == [200 * 4 + 10 * 20, 24000]


async def test_limit_zero_stops_paid_but_not_local(db):
    s = spending(db, monthly_limit_usd=0)
    with pytest.raises(Paused) as stop:
        await s.reserve(provider=Fake(), **ASK)
    assert stop.value.reason == "limit"
    await s.reserve(provider=Fake("ollama", "llava"), **ASK)
    await s.reserve(provider=Fake("openai_compat", "whatever"), **ASK)  # free unless priced


async def test_month_turns_over_in_utc(db):
    clock = Clock(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC))
    s = spending(db, clock, monthly_limit_usd=0.03)
    await s.reserve(provider=Fake(), **ASK)
    with pytest.raises(Paused):
        await s.reserve(provider=Fake(), **ASK)
    clock.now += timedelta(seconds=1)
    await s.reserve(provider=Fake(), **ASK)  # 2027-01-01 00:00:00 UTC: a new month
    assert (await s.usage("2026-12")).reserved_usd == pytest.approx(0.024)
    assert (await s.usage("2027-01")).reserved_usd == pytest.approx(0.024)
    # a clock with another offset is still read as UTC: this is 2026-12-31 19:00 UTC
    clock.now = datetime(2027, 1, 1, 3, 0, tzinfo=timezone(timedelta(hours=8)))
    await s.reserve(provider=Fake("ollama", "m"), **ASK)
    assert (await s.usage("2026-12")).people[0].calls == 2


async def test_lowering_the_limit_applies_at_the_next_call(db):
    cfg = Cfg(monthly_limit_usd=5)
    s = Spending(db, cfg, clock=Clock())
    await s.reserve(provider=Fake(), **ASK)
    cfg.values = SettingsValues(monthly_limit_usd=0.01)
    with pytest.raises(Paused):
        await s.reserve(provider=Fake(), **ASK)


async def test_no_price_pauses_only_with_a_limit(db):
    unknown = Fake("openai", "gpt-future")
    with pytest.raises(Paused) as stop:
        await spending(db, monthly_limit_usd=5).reserve(provider=unknown, **ASK)
    assert stop.value.reason == "no_price"
    s = spending(db)  # no limit: it runs, and is counted
    r = await s.reserve(provider=unknown, **ASK)
    await s.settle(r, (10, 10), 1)
    use = await s.usage("2026-12")
    assert (use.unpriced_calls, use.spent_usd, use.limit_usd) == (1, 0, None)


def test_dated_model_uses_the_base_price():
    assert lookup("anthropic", "claude-haiku-4-5-20251001", {}) == (1, 5)
    assert lookup("openai", "gpt-5.4-mini-2026-03-01", {}) == (0.75, 4.5)
    assert lookup("gemini", "gemini-4-neon", {}) == (3, 15)
    assert lookup("openai", "gpt-future", {}) is None
    assert lookup("ollama", "anything", {}) == (0, 0)
    assert lookup("openai_compat", "anything", {}) == (0, 0)
    prices = {"openai_compat:anything": [1, 2], "anthropic:claude-haiku-4-5": [9, 9]}
    assert lookup("openai_compat", "anything", prices) == (1, 2)
    assert lookup("anthropic", "claude-haiku-4-5-20251001", prices) == (9, 9)  # edited, via base


async def test_edited_price_survives_and_resets(tmp_path, db):
    box = SecretBox.open(tmp_path, has_secrets=False)
    store = await SettingsStore.load(db, box)
    await store.set_price("anthropic:claude-opus-5-5", 5.0, 6.0)
    again = await SettingsStore.load(db, box)  # a restart
    assert lookup("anthropic", "claude-opus-5-5", again.get().ai_prices) == (5, 6)
    assert lookup("anthropic", "claude-sonnet-5-5", again.get().ai_prices) == (2, 10)
    await again.set_price("anthropic:claude-opus-5-5", None, None)
    assert lookup("anthropic", "claude-opus-5-5", again.get().ai_prices) == (4, 20)
    assert (await SettingsStore.load(db, box)).get().ai_prices == {}


async def test_usage_by_person(db):
    await db.execute(
        "INSERT INTO users (id, issuer, subject, name, is_admin, created_at) "
        "VALUES (7, 'i', 's', 'Sam', 0, 'x')"
    )
    s = spending(db, monthly_limit_usd=5)
    ask = {**ASK, "person_id": 7}
    await s.settle(await s.reserve(provider=Fake(), **ask), (1000, 0), 1)
    await s.settle(await s.reserve(provider=Fake(), **ask), (0, 1000), 1)
    await s.reserve(provider=Fake(), **ASK)
    use = await s.usage("2026-12")
    assert (use.month, use.limit_usd, use.reserved_usd) == ("2026-12", 5, pytest.approx(0.024))
    assert use.spent_usd == pytest.approx(0.024)
    assert [(p.name, p.calls, round(p.usd, 6)) for p in use.people] == [
        ("Sam", 2, 0.024),
        ("Not attributed", 1, 0),
    ]


async def test_free_calls_run_even_when_the_limit_is_below_what_was_spent(db):
    cfg = Cfg(monthly_limit_usd=5)
    s = Spending(db, cfg, clock=Clock())
    await s.settle(await s.reserve(provider=Fake(), **ASK), (1000, 1000), 1)
    cfg.values = SettingsValues(monthly_limit_usd=0)  # lowered below what is already spent
    await s.reserve(provider=Fake("ollama", "llava"), **ASK)
    with pytest.raises(Paused):
        await s.reserve(provider=Fake(), **ASK)


def test_december_ends_in_january():
    from whatsit.spending import month_bounds

    assert month_bounds("2026-12") == ("2026-12-01T00:00:00.000000Z", "2027-01-01T00:00:00.000000Z")
    assert month_bounds("2026-11")[1] == "2026-12-01T00:00:00.000000Z"


async def test_a_late_answer_replaces_a_row_another_process_marked_lost(db):
    s = spending(db, monthly_limit_usd=5)
    r = await s.reserve(provider=Fake(), **BIG)
    await spending(db, monthly_limit_usd=5).recover()  # a second server starts on the same file
    await s.settle(r, (1000, 6000), 9)
    row = await db.fetchone("SELECT state, cost_micro FROM ai_usage")
    assert (row["state"], row["cost_micro"]) == ("settled", 1000 * 4 + 6000 * 20)
