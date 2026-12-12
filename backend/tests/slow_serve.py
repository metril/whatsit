"""Run by the restart test: the real server, but every picture takes half a minute to make.

It leaves `started.<pid>` in the data folder when a decode begins, so the test knows.
"""

import os
import sys
import time
from pathlib import Path

from whatsit import pictures
from whatsit.cli import main

data_dir = Path(sys.argv[sys.argv.index("--data-dir") + 1])


def slow(*_):
    (data_dir / f"started.{os.getpid()}").touch()
    time.sleep(30)


pictures.make_pictures = slow
raise SystemExit(main(sys.argv[1:]))
