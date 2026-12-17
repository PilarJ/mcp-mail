#!/usr/bin/env python3
"""Decides pass or fail for the three Sentry checks of the CI image.

The shell scripts only collect facts (image environment, files stored by the
mock Sentry, the probe's JSON); this file judges them, so tests/test_ci_checks.py
can feed it wrong facts and see a non-zero exit code.

  ci_checks.py release --sha SHA --image-env VALUE --app-release VALUE
  ci_checks.py event DIR --sha SHA --environment ENV --forbid TEXT [--forbid TEXT ...]
  ci_checks.py mcp < probe.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# What telemetry.scrub_event may keep, plus the "instance" tag added by before_send.
ALLOWED_EVENT_KEYS = {
    "event_id", "timestamp", "platform", "level", "logger", "release", "environment",
    "sdk", "exception", "logentry", "tags",
}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
HOME_PATH = re.compile(r"/(?:home|Users|root)/")
MAX_SECONDS = 5.0


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def check_release(sha: str, image_env: str, app_release: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        fail(f"expected value is not a full 40-character commit SHA: {sha!r}")
    if image_env != sha:
        fail(f"SENTRY_RELEASE in the image is {image_env!r}, expected {sha}")
    if app_release != sha:
        fail(f"the application passes release {app_release!r} to Sentry, expected {sha}")
    print(f"OK: SENTRY_RELEASE in the image = {image_env}")
    print(f"OK: release in the Sentry SDK of the application = {app_release}")


def envelope_events(body: bytes) -> list[dict]:
    """The event items of one Sentry envelope (JSON lines: header, then item pairs)."""
    events = []
    lines = iter(body.split(b"\n")[1:])
    for header_line in lines:
        if not header_line.strip():
            continue
        header = json.loads(header_line)
        payload = next(lines, b"")
        if header.get("type") == "event":
            events.append(json.loads(payload))
    return events


def check_event(directory: Path, sha: str, environment: str, forbidden: list[str]) -> None:
    bodies = sorted(directory.glob("*.body"))
    if not bodies:
        fail(f"the mock Sentry received no request in {directory}")
    events = [event for path in bodies for event in envelope_events(path.read_bytes())]
    if len(events) != 1:
        fail(f"expected exactly 1 event, the mock Sentry received {len(events)}")
    event = events[0]
    if event.get("release") != sha:
        fail(f"event release is {event.get('release')!r}, expected {sha}")
    if event.get("environment") != environment:
        fail(f"event environment is {event.get('environment')!r}, expected {environment!r}")
    extra = sorted(set(event) - ALLOWED_EVENT_KEYS)
    if extra:
        fail(f"event has fields outside the allow-list: {', '.join(extra)}")

    for path in [*bodies, *sorted(directory.glob("*.raw"))]:
        data = path.read_bytes()
        for index, needle in enumerate(forbidden):
            if needle.encode() in data:
                fail(f"synthetic value #{index + 1} found in {path.name}")
    payload = json.dumps(event)
    if EMAIL.search(payload):
        fail("an e-mail address is present in the event")
    if HOME_PATH.search(payload):
        fail("a home directory path is present in the event")
    print(f"OK: 1 event captured, release={event['release']} environment={event['environment']}")
    print(f"OK: event fields: {', '.join(sorted(event))}")
    print(f"OK: none of {len(forbidden)} synthetic values, no e-mail address, no home path in {len(bodies)} request body(ies)")


def check_mcp(result: dict) -> None:
    for error in result.get("errors") or []:
        fail(error)
    health = result.get("health") or {}
    if health.get("status") not in (200, 503):
        fail(f"GET /health/auth did not answer: {health.get('status')!r}")
    unauthenticated = result.get("unauthenticated_mcp") or {}
    if unauthenticated.get("status") != 401:
        fail(f"unauthenticated POST /mcp answered {unauthenticated.get('status')!r}, expected 401")
    if "bearer" not in unauthenticated.get("www_authenticate", "").lower():
        fail("401 from /mcp carries no WWW-Authenticate: Bearer header")
    if unauthenticated.get("seconds", MAX_SECONDS) >= MAX_SECONDS:
        fail("POST /mcp took too long to answer")
    if result.get("sentry_started") is not True:
        fail("Sentry was not started in the probe, the unreachable DSN was not exercised")
    if result.get("sentry_flush_seconds", 99) >= 15:
        fail("Sentry flush against the unreachable DSN took too long")
    server_name = (result.get("initialize") or {}).get("server_name")
    if not server_name:
        fail("MCP initialize returned no server name")
    names = result.get("tools")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        fail("MCP tools/list returned no tools")
    print(f"OK: GET /health/auth -> {health['status']} {health.get('body', '')}")
    print(f"OK: POST /mcp without token -> 401 in {unauthenticated['seconds']} s, {unauthenticated['www_authenticate']}")
    print(f"OK: Sentry unreachable, flush took {result['sentry_flush_seconds']} s")
    print(f"OK: initialize (in-memory client) -> server {server_name}")
    print(f"OK: tools/list -> {len(names)} tools: {', '.join(names)}")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    release = commands.add_parser("release")
    release.add_argument("--sha", required=True)
    release.add_argument("--image-env", required=True)
    release.add_argument("--app-release", required=True)
    event = commands.add_parser("event")
    event.add_argument("directory", type=Path)
    event.add_argument("--sha", required=True)
    event.add_argument("--environment", required=True)
    event.add_argument("--forbid", action="append", default=[])
    commands.add_parser("mcp")
    args = parser.parse_args(argv)

    if args.command == "release":
        check_release(args.sha, args.image_env, args.app_release)
    elif args.command == "event":
        check_event(args.directory, args.sha, args.environment, args.forbid)
    else:
        try:
            check_mcp(json.loads(sys.stdin.read()))
        except json.JSONDecodeError:
            fail("the probe printed no JSON result")


if __name__ == "__main__":
    main(sys.argv[1:])
