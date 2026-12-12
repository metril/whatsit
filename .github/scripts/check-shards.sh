#!/usr/bin/env bash
# Fails unless the backend test shards together hold every test exactly once.
# Usage (from backend/): ../.github/scripts/check-shards.sh <shard-count>
set -euo pipefail
total=${1:?shard count}
ids() { uv run pytest --collect-only -q -n0 "$@" | { grep '::' || true; } | sort; }
all=$(ids)
union=$(for i in $(seq 1 "$total"); do ids --shard "$i/$total"; done | sort)
if [ "$all" != "$union" ]; then
  echo "shards do not cover the tests exactly once" >&2
  diff <(echo "$all") <(echo "$union") >&2 || true
  exit 1
fi
echo "$(wc -l <<<"$all") tests, each in exactly one of $total shards"
