#!/usr/bin/env bash
# Usage: update-notes-digest.sh <image> <digest> < notes.md > notes.md
# Swaps the image digest line in existing release notes (a republish builds a new image).
set -euo pipefail
image=${1:?image} digest=${2:?digest}
while IFS= read -r line; do
  if [[ $line == "\`$image@sha256:"* ]]; then
    # shellcheck disable=SC2016 # backticks are Markdown
    printf '`%s@%s`\n' "$image" "$digest"
  else
    printf '%s\n' "$line"
  fi
done
