#!/usr/bin/env bash
# Usage: next-version.sh <ref> [<tip-ref>]
# Decides the release for <ref> from conventional commits and prints key=value lines
# (release, version, tag, bump, tagged, move_latest, move_minor, reason). Commit text is only ever
# read as data. Run it in a clone that has all tags and full history.
#
# - Base: the highest stable vX.Y.Z tag reachable from <ref>.
# - feat -> minor, fix/perf/revert -> patch, breaking -> major (minor while major is 0).
# - No tag yet: the first release is 0.1.0.
# - <ref> already tagged: that version again, never a bump.
# - With <tip-ref> (the current tip of main): if <ref> is not the tip, a newer commit
#   will release everything, so this one steps aside ("superseded"). It also steps
#   aside when a higher stable tag already exists, so an old commit never takes a
#   version or `latest` from a newer one. A version equal to a tag on another commit
#   counts as already taken.
# - move_latest: this is the highest stable version. move_minor: this is the highest
#   stable version of its X.Y, so the X.Y image tag may move to it.
set -euo pipefail

REF=${1:?usage: next-version.sh <ref> [<tip-ref>]}
TIP=${2:-}

STABLE='^v[0-9]+\.[0-9]+\.[0-9]+$'
sha=$(git rev-parse --verify "${REF}^{commit}")

# Highest stable tag among `git tag` arguments.
top_stable() { git tag "$@" -l 'v[0-9]*' --sort=-v:refname | { grep -E "$STABLE" || true; } | head -1; }

emit() { printf '%s\n' "$@"; }

# Is $1 (a version without "v") the highest stable version among those sharing $2 (a prefix)?
is_highest() {
  local top
  top=$(git tag -l "v${2}*" --sort=-v:refname | { grep -E "$STABLE" || true; } | head -1)
  [ "v$1" = "$top" ]
}

tagged=$(top_stable --points-at "$sha")
if [ -n "$tagged" ]; then
  if [ "$tagged" = "$(top_stable)" ]; then latest=true; else latest=false; fi
  v=${tagged#v}
  if is_highest "$v" "${v%.*}."; then minor=true; else minor=false; fi
  emit release=true "version=$v" "tag=$tagged" bump=none tagged=true "move_latest=$latest" "move_minor=$minor"
  exit 0
fi

if [ -n "$TIP" ] && [ "$(git rev-parse --verify "${TIP}^{commit}")" != "$sha" ]; then
  emit release=false reason=superseded
  echo "main has moved on; the newer commit releases these changes." >&2
  exit 0
fi

last=$(top_stable --merged "$sha")
if [ -n "$last" ]; then range="${last}..${sha}"; else range="$sha"; fi

bump=none
rank() { case $1 in major) echo 3 ;; minor) echo 2 ;; patch) echo 1 ;; *) echo 0 ;; esac; }
raise() { if [ "$(rank "$1")" -gt "$(rank "$bump")" ]; then bump=$1; fi; }

scope='(\([^)]*\))?'
while read -r c; do
  [ -n "$c" ] || continue
  subject=$(git log -1 --format=%s "$c")
  body=$(git log -1 --format=%b "$c")
  parents=$(git log -1 --format=%p "$c" | wc -w)
  # Lines that name a change: the subject, squash bullets, and a merge's PR title.
  lines=$subject
  bullets=$(grep -E '^\* ' <<<"$body" | sed 's/^\* //' || true)
  [ -z "$bullets" ] || lines+=$'\n'"$bullets"
  if [ "$parents" -gt 1 ]; then
    title=$(grep -m1 -v '^[[:space:]]*$' <<<"$body" || true)
    [ -z "$title" ] || lines+=$'\n'"$title"
  fi
  if grep -Eq "^[a-z]+${scope}!:" <<<"$lines" \
    || grep -Eq "^BREAKING[ -]CHANGE${scope}:" <<<"$body"; then
    raise major
  elif grep -Eq "^feat${scope}:" <<<"$lines"; then
    raise minor
  elif grep -Eq "^(fix|perf|revert)${scope}:|^Revert \"" <<<"$lines"; then
    raise patch
  fi
done < <(git rev-list "$range")

if [ "$bump" = none ]; then
  emit release=false bump=none reason=nothing-releasable
  exit 0
fi

if [ -z "$last" ]; then
  next=0.1.0
else
  [[ $last =~ ^v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]
  major=${BASH_REMATCH[1]} minor=${BASH_REMATCH[2]} patch=${BASH_REMATCH[3]}
  effective=$bump
  if [ "$bump" = major ] && [ "$major" = 0 ]; then effective=minor; fi
  case $effective in
    major) next="$((major + 1)).0.0" ;;
    minor) next="${major}.$((minor + 1)).0" ;;
    patch) next="${major}.${minor}.$((patch + 1))" ;;
  esac
fi

highest=$(top_stable)
if [ -n "$highest" ] && {
  [ "${highest#v}" = "$next" ] || [ "$(printf '%s\n%s\n' "${highest#v}" "$next" | sort -V | tail -1)" != "$next" ]
}; then
  emit release=false reason=superseded
  echo "tag $highest already exists at or above $next." >&2
  exit 0
fi

emit release=true "version=$next" "tag=v$next" "bump=$bump" tagged=false move_latest=true move_minor=true
