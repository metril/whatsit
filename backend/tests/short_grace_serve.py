"""Run by the shutdown test: the real server, with its grace period for open requests cut to 1 s."""

import sys

from whatsit import cli

cli.GRACEFUL_SHUTDOWN_S = 1
raise SystemExit(cli.main(sys.argv[1:]))
