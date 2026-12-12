"""The monthly limit. Money is whole millionths of a dollar; a dollar per million tokens is one
millionth per token. A call is reserved at the most it can cost, by one statement that also checks
the limit, so parallel jobs and several processes can never overshoot it."""

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from whatsit.ai.prices import Rate, lookup
from whatsit.ai.types import PauseReason, Provider
from whatsit.db import Database
from whatsit.schemas import PersonUse, Usage

LOST_OUTPUT = 1500  # what a call with no answer is counted at, besides its input


class Paused(Exception):
    def __init__(self, reason: PauseReason) -> None:
        super().__init__(reason)
        self.reason: PauseReason = reason


@dataclass(frozen=True)
class Reservation:
    id: int
    input_bound: int
    max_output: int
    micro: int  # what is held back


def micro(tokens_in: int, tokens_out: int, rate: Rate | None) -> int:
    if rate is None:
        return 0
    # round() first: 1000 * 0.1 must not become 101 through float noise
    return math.ceil(round(tokens_in * rate.input_usd + tokens_out * rate.output_usd, 6))


def utc_now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def month_bounds(month: str) -> tuple[str, str]:
    year, number = int(month[:4]), int(month[5:7])
    after = (year + number // 12, number % 12 + 1)
    return (
        f"{year:04d}-{number:02d}-01T00:00:00.000000Z",
        f"{after[0]:04d}-{after[1]:02d}-01T00:00:00.000000Z",
    )


_COUNTED = "CASE state WHEN 'reserved' THEN reserved_micro ELSE cost_micro END"


class Spending:
    def __init__(self, db: Database, settings, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._db = db
        self._settings = settings  # anything with .get() -> SettingsValues
        self._clock = clock

    def _rate(self, provider: str, model: str) -> Rate | None:
        return lookup(provider, model, self._settings.get().ai_prices)

    async def reserve(
        self,
        *,
        person_id: int | None,
        group_id: str | None,
        task: str,
        provider: Provider,
        input_bound: int,
        max_output: int,
    ) -> Reservation:
        values = self._settings.get()
        limit = values.monthly_limit_usd
        rate = self._rate(provider.name, provider.model)
        if rate is None and limit is not None:
            raise Paused("no_price")
        held = micro(input_bound, max_output, rate)
        now = self._clock()
        start, end = month_bounds(stamp(now)[:7])
        # One statement decides: the row exists only if this month's total plus this fits.
        rows = await self._db.fetchall(
            "INSERT INTO ai_usage (person_id, group_id, task, provider, model, state, "
            "reserved_micro, priced, input_tokens, created_at) "
            "SELECT ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ? "
            f"WHERE ? IS NULL OR ? = 0 OR (SELECT COALESCE(SUM({_COUNTED}), 0) FROM ai_usage "
            "WHERE created_at >= ? AND created_at < ?) + ? <= ? "
            "RETURNING id",
            (
                person_id, group_id, task, provider.name, provider.model, held,
                int(rate is not None), input_bound, stamp(now),
                None if limit is None else 1, held, start, end, held,
                None if limit is None else round(limit * 1_000_000),
            ),
        )  # fmt: skip
        if not rows:
            raise Paused("limit")
        return Reservation(rows[0]["id"], input_bound, max_output, held)

    async def _close(
        self, r: Reservation, state: str, cost: int, tin: int, tout: int, ms: int, *, late=False
    ):
        # A real answer may also replace a row another process's recover() marked lost.
        was = "state IN ('reserved', 'lost')" if late else "state = 'reserved'"
        await self._db.execute(
            "UPDATE ai_usage SET state = ?, cost_micro = ?, input_tokens = ?, output_tokens = ?, "
            f"ms = ? WHERE id = ? AND {was}",
            (state, cost, tin, tout, ms, r.id),
        )

    async def _row(self, r: Reservation):
        return await self._db.fetchone("SELECT provider, model FROM ai_usage WHERE id = ?", (r.id,))

    async def settle(self, r: Reservation, tokens: tuple[int, int] | None, ms: int) -> None:
        """Answered, even if refused or cut off. Without counts it is settled at the reservation."""
        row = await self._row(r)
        if tokens is None:
            await self._close(r, "settled", r.micro, r.input_bound, r.max_output, ms, late=True)
            return
        cost = micro(*tokens, self._rate(row["provider"], row["model"]))
        await self._close(r, "settled", cost, *tokens, ms, late=True)

    async def release(self, r: Reservation) -> None:
        """Nothing was billed: the service answered with an error status or never got it."""
        await self._close(r, "settled", 0, 0, 0, 0)

    async def lost(self, r: Reservation) -> None:
        """Sent, but no answer: the input bound plus 1500 output tokens, never more than held."""
        # Shielded: a cancelled job must still be counted.
        await asyncio.shield(self._lose(r))

    async def _lose(self, r: Reservation) -> None:
        row = await self._row(r)
        cost = micro(r.input_bound, LOST_OUTPUT, self._rate(row["provider"], row["model"]))
        await self._close(r, "lost", min(cost, r.micro), r.input_bound, LOST_OUTPUT, 0)

    async def recover(self) -> None:
        """At start: whatever was reserved when the last process stopped was sent, not answered."""
        for row in await self._db.fetchall(
            "SELECT id, reserved_micro, input_tokens FROM ai_usage WHERE state = 'reserved'"
        ):
            await self._lose(Reservation(row["id"], row["input_tokens"], 0, row["reserved_micro"]))

    async def usage(self, month: str) -> Usage:
        start, end = month_bounds(month)
        rows = await self._db.fetchall(
            "SELECT u.person_id, COALESCE(p.name, 'Not attributed') AS name, COUNT(*) AS calls, "
            "COALESCE(SUM(CASE WHEN u.state = 'reserved' THEN 0 ELSE u.cost_micro END), 0) "
            "AS spent, "
            "COALESCE(SUM(CASE WHEN u.state = 'reserved' THEN u.reserved_micro ELSE 0 END), 0) "
            "AS held, "
            "COALESCE(SUM(1 - u.priced), 0) AS unpriced "
            "FROM ai_usage u LEFT JOIN users p ON p.id = u.person_id "
            "WHERE u.created_at >= ? AND u.created_at < ? GROUP BY u.person_id "
            "ORDER BY spent DESC, name",
            (start, end),
        )
        limit = self._settings.get().monthly_limit_usd
        return Usage(
            month=month,
            limit_usd=limit,
            spent_usd=sum(r["spent"] for r in rows) / 1e6,
            reserved_usd=sum(r["held"] for r in rows) / 1e6,
            unpriced_calls=sum(r["unpriced"] for r in rows),
            people=[
                PersonUse(name=r["name"], calls=r["calls"], usd=r["spent"] / 1e6) for r in rows
            ],
        )
