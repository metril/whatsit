#!/usr/bin/env bash
# Tests for next-version.sh and release-notes.sh. Run: .github/scripts/test-version.sh
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com

PASS=0
FAIL=0
REPO=""

new_repo() {
  REPO="$WORK/r$((PASS + FAIL))"
  git init -q -b main "$REPO"
  cd "$REPO"
}

# commit "<subject>" ["<body>"]; the message is passed through a file, never a shell string.
commit() {
  local f="$WORK/msg"
  printf '%s\n' "$1" >"$f"
  if [ -n "${2:-}" ]; then printf '\n%s\n' "$2" >>"$f"; fi
  git commit -q --allow-empty -F "$f"
}

# run <ref> [<tip>]: prints the script's key=value output
run() { "$HERE/next-version.sh" "$@" 2>/dev/null; }

# expect <name> "<key=value ...>" <ref> [<tip>]: every listed pair must be in the output
expect() {
  local name=$1 want=$2 out
  shift 2
  out=$(run "$@") || out="(script failed)"
  local ok=1 pair
  for pair in $want; do
    grep -qxF -- "$pair" <<<"$out" || ok=0
  done
  if [ "$ok" = 1 ]; then
    PASS=$((PASS + 1))
    echo "ok   - $name"
  else
    FAIL=$((FAIL + 1))
    echo "FAIL - $name"
    echo "  wanted: $want"
    echo "  got:    $(tr '\n' ' ' <<<"$out")"
  fi
}

new_repo; commit "feat: first"
expect "first release is 0.1.0 for a feat" "release=true version=0.1.0 tag=v0.1.0 bump=minor tagged=false" HEAD

new_repo; commit "fix: first"
expect "first release is 0.1.0 for a fix" "release=true version=0.1.0" HEAD

new_repo; commit "feat!: first"
expect "first release is 0.1.0 even when breaking" "release=true version=0.1.0" HEAD

new_repo; commit "docs: only"; commit "chore: more"
expect "docs and chores alone release nothing" "release=false" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "feat: b"
expect "feat bumps the minor" "release=true version=0.2.0 bump=minor move_latest=true" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "fix: b"
expect "fix bumps the patch" "release=true version=0.1.1 bump=patch" HEAD

new_repo; commit "feat: a"; git tag v0.3.2; commit "perf: b"
expect "perf bumps the patch" "version=0.3.3" HEAD

new_repo; commit "feat: a"; git tag v0.3.2; commit "revert: b"
expect "revert bumps the patch" "version=0.3.3" HEAD

new_repo; commit "feat: a"; git tag v0.3.2; commit 'Revert "feat: b"'
expect "git's default Revert subject bumps the patch" "version=0.3.3" HEAD

new_repo; commit "feat: a"; git tag v0.3.2; commit "fix!: b"
expect "breaking at 0.x bumps the minor" "version=0.4.0 bump=major" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "feat!: b"
expect "breaking at 1.x bumps the major" "version=2.0.0 bump=major" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "feat(ui)!: b"
expect "breaking with a scope" "version=2.0.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "fix: b" "BREAKING CHANGE: the thing changed"
expect "BREAKING CHANGE in the body" "version=2.0.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "fix: b" "Some text.

BREAKING-CHANGE: hyphen form"
expect "BREAKING-CHANGE footer after a paragraph" "version=2.0.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "fix: b" "this is not a BREAKING CHANGE: just prose"
expect "BREAKING CHANGE mid-line is not a footer" "version=1.2.4" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "feat(ui): b"
expect "scoped feat" "version=1.3.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "fix(api/core): b"
expect "scoped fix" "version=1.2.4" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "docs: b"; commit "feat: c"; commit "fix: d"
expect "highest bump wins" "version=1.3.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "docs: b" "* fix: a squashed change
* chore: another"
expect "squash bullets count" "version=1.2.4" HEAD

new_repo; commit "feat: a"; git tag v1.2.3; commit "chore: b" "feat: not a bullet or footer"
expect "a feat line in a plain body does not count" "release=false" HEAD

new_repo; commit "feat: a"; git tag v1.2.3
git checkout -q -b side; commit "feat: on a branch"; git checkout -q main; commit "chore: on main"
git merge -q --no-ff side -m "Merge branch 'side'"
expect "merge commit: the merged branch's commits count" "version=1.3.0" HEAD

new_repo; commit "feat: a"; git tag v1.2.3
git checkout -q -b side; commit "wip: stuff"; git checkout -q main; commit "chore: on main"
git merge -q --no-ff side -m "Merge pull request #7 from o/side" -m "fix: the PR title"
expect "merge commit: a PR title in the merge body counts" "version=1.2.4" HEAD

new_repo; commit "feat: a"; git tag v1.2.3
git checkout -q -b side; commit "wip: stuff"; git checkout -q main; commit "chore: on main"
git merge -q --no-ff side -m "Merge branch 'side'"
expect "merge commit alone releases nothing" "release=false" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "feat: b"; git tag v0.2.0
expect "already tagged: republish, never bump" "release=true version=0.2.0 tag=v0.2.0 tagged=true move_latest=true" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "feat: b"; git tag v0.2.0; commit "docs: c"
expect "tagged commit republished by sha while main is ahead" "version=0.2.0 tagged=true" "$(git rev-parse HEAD~1)"

new_repo; commit "feat: a"; git tag v0.1.0; commit "fix: b"; git tag v0.1.1; commit "feat: c"; git tag v0.2.0
expect "republishing an old tag does not take latest" "version=0.1.1 tagged=true move_latest=false" "$(git rev-parse v0.1.1)"

new_repo; commit "feat: a"; git tag v1.0.0; commit "feat: b"; git tag v1.1.0-rc.1; commit "chore: c"
expect "prerelease tags are not the base: the range starts at the stable tag" "version=1.1.0" HEAD

new_repo; commit "feat: a"; git tag v1.0.0; commit "feat: b"; git tag v1.1.0-rc.1; commit "fix: c"
expect "a prerelease tag does not hide commits before it" "version=1.1.0 bump=minor" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "fix: b"; old=$(git rev-parse HEAD); commit "feat: c"
expect "an older commit is superseded when main moved on" "release=false reason=superseded" "$old" HEAD

new_repo; commit "feat: a"; git tag v0.1.0; commit "fix: b"; old=$(git rev-parse HEAD); commit "feat: c"; git tag v0.2.0
expect "an older commit cannot take a version below an existing tag" "release=false reason=superseded" "$old"

new_repo; commit "feat: a"; git tag v0.1.0; commit "fix: b"
expect "tip check passes when ref is the tip" "release=true version=0.1.1" HEAD HEAD

new_repo
# shellcheck disable=SC2016 # the quotes are the point
commit 'fix: it says "hi" `id` $(touch pwned) ${HOME} \ ; rm -rf /' 'body with `ticks` and $(touch pwned2) and "quotes"
BREAKING CHANGE: quoted "thing" `x` $(touch pwned3)'
expect "hostile text is data" "release=true version=0.1.0 bump=major" HEAD
if [ -e pwned ] || [ -e pwned2 ] || [ -e pwned3 ]; then FAIL=$((FAIL + 1)); echo "FAIL - shell expansion happened"; else PASS=$((PASS + 1)); echo "ok   - nothing was executed"; fi

# --- release notes ---
new_repo; commit "feat: a"; git tag v0.1.0
commit "feat(ui): add shelf view"; commit "fix: stop crashing"; commit "docs: words"
# shellcheck disable=SC2016
commit 'perf: faster $(touch pwned4)'
commit "feat!: remove old thing"
notes=$("$HERE/release-notes.sh" v0.1.0 HEAD "sha256:abc" "ghcr.io/example/app")
check_notes() {
  if grep -qF -- "$2" <<<"$notes"; then PASS=$((PASS + 1)); echo "ok   - $1"; else FAIL=$((FAIL + 1)); echo "FAIL - $1"; fi
}
check_notes "notes: features heading" "### Features"
check_notes "notes: fixes heading" "### Fixes"
check_notes "notes: breaking heading" "### Breaking changes"
check_notes "notes: scoped entry" "**ui:** add shelf view"
check_notes "notes: other changes" "### Other changes"
check_notes "notes: performance" "faster \$(touch pwned4)"
check_notes "notes: digest" "ghcr.io/example/app@sha256:abc"
if [ -e pwned4 ]; then FAIL=$((FAIL + 1)); echo "FAIL - notes executed text"; else PASS=$((PASS + 1)); echo "ok   - notes executed nothing"; fi

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
