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
while IFS= read -r line; do
  [ -n "$line" ] || continue
  if [[ $line =~ $conv ]]; then
    type=${BASH_REMATCH[1]} sc=${BASH_REMATCH[3]} bang=${BASH_REMATCH[4]} text=${BASH_REMATCH[5]}
    entry="- ${sc:+**${sc}:** }${text}"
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
done < <(git log --no-merges --format=%s "$range")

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
