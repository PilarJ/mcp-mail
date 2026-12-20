#!/bin/sh
# Fails unless the real server container (CMD mail-mcp, dummy settings) keeps
# answering while its SENTRY_DSN points to a closed port: /health/auth answers,
# /mcp refuses an unauthenticated request with 401, and initialize + tools/list
# succeed over fastmcp's in-memory transport with the application's tools.
# Usage: scripts/check-sentry-down.sh IMAGE CONTAINER_NAME
set -eu

image="${1:?usage: $0 IMAGE CONTAINER_NAME}"
name="${2:?usage: $0 IMAGE CONTAINER_NAME}"
here=$(dirname "$0")

# No published ports: every request runs inside the container's own network.
docker run -d --name "$name" --env-file "$here/ci-dummy.env" \
    -e SENTRY_DSN=http://publickey@127.0.0.1:9/1 "$image" > /dev/null

probe=$(docker exec -i "$name" python - < "$here/probe_mcp_server.py") || {
    echo "FAIL: the probe could not run in the container" >&2
    docker logs --tail 40 "$name" >&2 || true
    exit 1
}
echo "probe result: $probe"

running=$(docker inspect --format '{{.State.Running}}' "$name")
if [ "$running" != true ]; then
    echo "FAIL: the server container is not running after the probe" >&2
    docker logs --tail 40 "$name" >&2 || true
    exit 1
fi
echo "server container still running"

printf '%s' "$probe" | python3 "$here/ci_checks.py" mcp
