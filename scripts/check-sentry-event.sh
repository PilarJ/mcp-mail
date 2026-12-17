#!/bin/sh
# Fails unless a synthetic error, reported by the image's own telemetry code to
# a mock Sentry, arrives once, with the commit SHA as release and without the
# synthetic e-mail address, fake password or any other personal data.
# Usage: scripts/check-sentry-event.sh IMAGE EXPECTED_SHA CONTAINER_NAME MOCK_DIR
# MOCK_DIR is the directory of a running scripts/mock_sentry.py.
set -eu

image="${1:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME MOCK_DIR}"
sha="${2:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME MOCK_DIR}"
name="${3:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME MOCK_DIR}"
mock_dir="${4:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME MOCK_DIR}"
here=$(dirname "$0")

port=$(cat "$mock_dir/port")
echo "mock Sentry listens on 127.0.0.1:$port"

# Host network only so the container can reach the mock bound to runner localhost.
docker run --rm -i --name "$name" --network host --env-file "$here/ci-dummy.env" \
    -e "SENTRY_DSN=http://publickey@127.0.0.1:$port/1" \
    --entrypoint python "$image" - < "$here/emit_sentry_event.py"

echo "requests stored by the mock Sentry:"
ls "$mock_dir/requests"

python3 "$here/ci_checks.py" event "$mock_dir/requests" --sha "$sha" --environment testing \
    --forbid user@example.invalid \
    --forbid ci-fake-password-Zq81 \
    --forbid mailbox@example.invalid \
    --forbid ci-dummy-imap-password \
    --forbid ci-dummy-smtp-password \
    --forbid ci-dummy-client-secret
