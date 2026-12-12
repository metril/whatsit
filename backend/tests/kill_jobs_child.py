"""Run by test_job_resumes_after_kill: starts a reading whose AI never answers, says so, waits."""

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

from jobs_kit import HANG, Clock, Fake, World


async def main(path: Path) -> None:
    clock = Clock(datetime.now(UTC))
    world = await World.open(path, Fake(HANG, announce="calling"), clock=clock)
    await world.shot()
    clock.advance(30)
    await world.jobs.drain()


asyncio.run(main(Path(sys.argv[1])))
