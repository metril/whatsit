#!/usr/bin/env bash
# Usage: verify-release.sh [--first-attempt] <sha> <tag> <version> [<tip-ref>]
# The recheck right before named image tags are pushed. Job outputs can be old (a re-run of
# failed jobs reuses them), so the plan is recomputed from the repository as it is now and
# must still give the same version. Prints the fresh next-version.sh output and skip=false on
# success.
# A commit that a newer one has superseded is normal when two merges land close together. On
# the first attempt it is a clean skip (prints skip=true, exit 0); on a re-run it is an error,
# because someone is trying to publish something that is no longer current. A tag that
# points at another commit is always an error.
set -euo pipefail

first=false
if [ "${1:-}" = --first-attempt ]; then
  first=true
  shift
fi

sha=$(git rev-parse --verify "${1:?sha}^{commit}")
tag=${2:?tag}
version=${3:?version}
tip=${4:-}

if existing=$(git rev-parse -q --verify "refs/tags/${tag}^{commit}"); then
  if [ "$existing" != "$sha" ]; then
    echo "$tag already points at $existing, not $sha; refusing to publish." >&2
    exit 1
  fi
fi

fresh=$("$(dirname "$0")/next-version.sh" "$sha" ${tip:+"$tip"})
if [ "$first" = true ] && grep -qx 'release=false' <<<"$fresh" && grep -qx 'reason=superseded' <<<"$fresh"; then
  echo "A newer commit supersedes $sha; nothing to publish." >&2
  echo skip=true
  exit 0
fi
if ! grep -qx 'release=true' <<<"$fresh" || ! grep -qx "version=$version" <<<"$fresh"; then
  echo "The plan changed since this run was planned; refusing to publish $version:" >&2
  echo "$fresh" >&2
  exit 1
fi
echo "$fresh"
echo skip=false
