#!/bin/sh
# Fails unless the image carries the commit SHA as SENTRY_RELEASE and the
# application's Sentry setup passes exactly that value as the release.
# Usage: scripts/check-release-sha.sh IMAGE EXPECTED_SHA CONTAINER_NAME
set -eu

image="${1:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME}"
sha="${2:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME}"
name="${3:?usage: $0 IMAGE EXPECTED_SHA CONTAINER_NAME}"
here=$(dirname "$0")

image_env=$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$image" \
    | sed -n 's/^SENTRY_RELEASE=//p')
echo "SENTRY_RELEASE in the image environment: '$image_env'"

# The DSN points to a closed port: nothing is sent, the SDK only has to start.
app_release=$(docker run --rm -i --name "$name" --env-file "$here/ci-dummy.env" \
    -e SENTRY_DSN=http://publickey@127.0.0.1:9/1 \
    --entrypoint python "$image" - < "$here/print_sentry_release.py")
echo "release in the Sentry SDK of the application: '$app_release'"

python3 "$here/ci_checks.py" release --sha "$sha" --image-env "$image_env" --app-release "$app_release"
