#!/usr/bin/env bash
# Usage: check-image.sh <image-ref> <expected-version>
# Runs the image the way it is meant to run (read-only root, tmpfs /tmp, default port),
# waits for the image's own HEALTHCHECK to report healthy, and checks the reported version.
set -euo pipefail
image=${1:?image} expected=${2:?expected version}
name="whatsit-check-$$-$RANDOM"
trap 'docker rm -fv "$name" >/dev/null 2>&1 || true' EXIT

# Only the check interval is shortened, so the HEALTHCHECK command itself is what runs.
docker run -d --name "$name" --read-only --tmpfs /tmp --health-interval 2s --health-start-period 5s "$image" >/dev/null
status=starting
for _ in $(seq 1 60); do
  status=$(docker inspect --format '{{.State.Health.Status}}' "$name")
  [ "$status" = healthy ] && break
  sleep 1
done
if [ "$status" != healthy ]; then
  echo "Container never became healthy (last status: $status)" >&2
  docker logs "$name" >&2 || true
  exit 1
fi
body=$(docker exec "$name" python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/api/v1/health').read().decode())")
echo "$body"
case $body in *"\"version\":\"$expected\""*) ;; *) echo "Expected version $expected" >&2; exit 1 ;; esac
echo "healthy, version $expected"
