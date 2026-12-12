"""Run by test_save_resumes_after_sigkill: starts saving one draft, and when Homebox has kept the
new item (and written it to its state file) says so and waits to be killed."""

import asyncio
import sys
from pathlib import Path

import respx
from save_kit import SESSION, open_world


async def main(path: Path) -> None:
    with respx.mock(assert_all_called=False) as mock:
        world = await open_world(mock, path, state_file=path / "homebox.json")
        await world.seed(box=[0.1, 0.1, 0.5, 0.5])

        async def hang() -> None:
            print("wrote", flush=True)
            await asyncio.Event().wait()

        world.fake.after_write = hang
        saver = world.saver()
        await saver.save_session(SESSION)
        await saver.drain()


asyncio.run(main(Path(sys.argv[1])))
