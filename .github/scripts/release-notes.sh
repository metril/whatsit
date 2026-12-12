#!/usr/bin/env bash
# Usage: release-notes.sh <previous-tag-or-empty> <ref> <image-digest> <image-name>
# Prints Markdown release notes grouped by commit type. Commit text is only printed.
set -euo pipefail

prev=${1:-}
ref=${2:?ref}
digest=${3:?digest}
image=${4:?image}

if [ -n "$prev" ]; then range="${prev}..${ref}"; else range="$ref"; fi

features=() fixes=() perf=() other=() breaking=()
conv='^([a-z]+)(\(([^)]*)\))?(!)?: (.*)$'
footer='^BREAKING[ -]CHANGE(\([^)]*\))?: (.*)$'

add() {
  local line=$1
  if [[ $line =~ $conv ]]; then
    local type=${BASH_REMATCH[1]} sc=${BASH_REMATCH[3]} bang=${BASH_REMATCH[4]} text=${BASH_REMATCH[5]}
    local entry="- ${sc:+**${sc}:** }${text}"
    [ -z "$bang" ] || breaking+=("$entry")
    case $type in
      feat) features+=("$entry") ;;
      fix | revert) fixes+=("$entry") ;;
      perf) perf+=("$entry") ;;
      *) other+=("$entry") ;;
    esac
  else
    case $line in Merge\ *) ;; *) other+=("- $line") ;; esac
  fi
}

# The same lines next-version.sh counts: subject, squash bullets, a merge's PR title, and
# BREAKING CHANGE footers.
while read -r c; do
  [ -n "$c" ] || continue
  subject=$(git log -1 --format=%s "$c")
  body=$(git log -1 --format=%b "$c")
  parents=$(git log -1 --format=%p "$c" | wc -w)
  add "$subject"
  while IFS= read -r bullet; do
    # A squash message also holds stray lines ("wip", "fix typo"); only conventional ones count.
    if [[ $bullet =~ $conv ]]; then add "$bullet"; fi
  done < <(grep -E '^\* ' <<<"$body" | sed 's/^\* //' || true)
  if [ "$parents" -gt 1 ]; then
    title=$(grep -m1 -v '^[[:space:]]*$' <<<"$body" || true)
    [ -z "$title" ] || add "$title"
  fi
  while IFS= read -r line; do
    if [[ $line =~ $footer ]]; then breaking+=("- ${BASH_REMATCH[2]}"); fi
  done <<<"$body"
done < <(git rev-list "$range")

section() {
  local title=$1
  shift
  [ "$#" -gt 0 ] || return 0
  printf '### %s\n\n' "$title"
  printf '%s\n' "$@"
  printf '\n'
}

section "Breaking changes" "${breaking[@]}"
section "Features" "${features[@]}"
section "Fixes" "${fixes[@]}"
section "Performance" "${perf[@]}"
section "Other changes" "${other[@]}"
# shellcheck disable=SC2016 # backticks are Markdown
printf '### Image\n\n`%s@%s`\n' "$image" "$digest"
