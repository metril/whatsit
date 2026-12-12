"""Run by the memory tests: makes pictures from the files given and prints, for each, the result
and the peak memory so far (MB above an idle process). Give a small file before a large one and the
second figure is the cost of the extra pixels."""

import resource
import sys
from pathlib import Path

from whatsit import pictures

base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
for name in sys.argv[1:]:
    src = Path(name)
    made = pictures.make_pictures(src, src.with_suffix(".v"), src.with_suffix(".t"))
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 - base
    print(f"{made} {peak:.0f}", flush=True)
