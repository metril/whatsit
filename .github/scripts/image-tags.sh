#!/usr/bin/env bash
# Usage: image-tags.sh <image> <version> <move_minor> <move_latest>
# Prints the named tags to add, one per line.
set -euo pipefail
image=${1:?image} version=${2:?version} minor=${3:?move_minor} latest=${4:?move_latest}
echo "$image:$version"
if [ "$minor" = true ]; then echo "$image:${version%.*}"; fi
if [ "$latest" = true ]; then echo "$image:latest"; fi
