#!/bin/sh
# Fails unless authenticated HTTP works over the REAL transport while Sentry is
# down, and unauthenticated or wrongly authenticated requests are refused.
# Starts the test image (Dockerfile.test: production image + mock GitHub + launcher)
# with `--network none`: nothing outside the container is reachable, GitHub is
# the mock inside it, SENTRY_DSN points to a closed port. Synthetic values only.
# Usage: scripts/check-http-auth.sh TEST_IMAGE CONTAINER_NAME
set -eu

image="${1:?usage: $0 TEST_IMAGE CONTAINER_NAME}"
name="${2:?usage: $0 TEST_IMAGE CONTAINER_NAME}"
here=$(dirname "$0")

docker run -d --name "$name" --network none --env-file "$here/ci-dummy.env" \
    -e JWT_SIGNING_KEY=ci-synthetic-signing-key-not-a-secret-0123456789 \
    -e SENTRY_DSN=http://publickey@127.0.0.1:9/1 "$image" > /dev/null

probe=$(docker exec -i "$name" python - < "$here/probe_http_auth.py") || {
    echo "FAIL: the probe could not run in the container" >&2
    docker logs --tail 60 "$name" >&2 || true
    exit 1
}
echo "probe facts: $probe"

running=$(docker inspect --format '{{.State.Running}}' "$name")
if [ "$running" != true ]; then
    echo "FAIL: the server container is not running after the probe" >&2
    docker logs --tail 60 "$name" >&2 || true
    exit 1
fi

printf '%s' "$probe" | python3 "$here/ci_checks.py" httpauth
