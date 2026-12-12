#!/usr/bin/env bash
# Usage: verify-release.sh <sha> <tag> <version> [<tip-ref>]
# The recheck right before named image tags are pushed. Job outputs can be old (a re-run of
# failed jobs reuses them), so the plan is recomputed from the repository as it is now and
# must still give the same version. Prints the fresh next-version.sh output on success.
set -euo pipefail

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
if ! grep -qx 'release=true' <<<"$fresh" || ! grep -qx "version=$version" <<<"$fresh"; then
  echo "The plan changed since this run was planned; refusing to publish $version:" >&2
  echo "$fresh" >&2
  exit 1
fi
echo "$fresh"
