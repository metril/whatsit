"""Run by the memory tests: makes pictures from one file and prints the peak memory it needed."""

import resource
import sys
from pathlib import Path

from whatsit import pictures

base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
src = Path(sys.argv[1])
made = pictures.make_pictures(src, src.with_suffix(".v"), src.with_suffix(".t"))
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 - base
print(f"{made} {peak:.0f}")
