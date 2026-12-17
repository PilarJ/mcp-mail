"""The CI checks of scripts/ must be able to fail: each gets bad input and must exit non-zero.

Every negative case has a positive control, so a check that always fails would not pass here.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parent.parent / "scripts"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
EMAIL = "user@example.invalid"
PASSWORD = "ci-fake-password-Zq81"
FORBID = ["--forbid", EMAIL, "--forbid", PASSWORD]


def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "ci_checks.py"), *args],
        input=stdin, capture_output=True, text=True,
    )
    # Shown in the CI log (pytest -s): the red output of each negative case.
    print(f"ci_checks.py {args[0]} -> exit {result.returncode}: {(result.stderr or result.stdout).strip()}")
    return result


def safe_event(**changes) -> dict:
    event = {
        "event_id": "a" * 32, "level": "error", "release": SHA, "environment": "testing",
        "exception": {"values": [{"type": "RuntimeError", "stacktrace": {"frames": []}}]},
    }
    return {**event, **changes}


def write_request(directory: Path, event: dict, number: int = 1) -> None:
    header = json.dumps({"event_id": "a" * 32, "dsn": "http://publickey@127.0.0.1:1/1"})
    item = json.dumps({"type": "event"})
    body = "\n".join([header, item, json.dumps(event)]).encode()
    (directory / f"{number:04d}.body").write_bytes(body)
    (directory / f"{number:04d}.raw").write_bytes(gzip.compress(body))


def event_args(directory: Path, sha: str = SHA) -> list[str]:
    return ["event", str(directory), "--sha", sha, "--environment", "testing", *FORBID]


# --- 1. release SHA ---------------------------------------------------------------

def test_release_matches() -> None:
    assert run("release", "--sha", SHA, "--image-env", SHA, "--app-release", SHA).returncode == 0


@pytest.mark.parametrize(
    ("image_env", "app_release"),
    [(OTHER_SHA, SHA), (SHA, OTHER_SHA), ("", SHA), (SHA, ""), ("", "")],
    ids=["wrong image env", "wrong app release", "empty GIT_SHA", "app drops release", "all empty"],
)
def test_release_mismatch_fails(image_env: str, app_release: str) -> None:
    result = run("release", "--sha", SHA, "--image-env", image_env, "--app-release", app_release)
    assert result.returncode != 0
    assert "FAIL" in result.stderr


def test_release_script_fails_on_wrong_sha_from_docker(tmp_path: Path) -> None:
    """The shell script end to end, with a stub docker that reports a different SHA."""
    stub = tmp_path / "docker"
    stub.write_text(
        '#!/bin/sh\ncase "$1" in\n'
        f'  image) echo "SENTRY_RELEASE={OTHER_SHA}" ;;\n'
        f'  run) cat > /dev/null; echo "{OTHER_SHA}" ;;\nesac\n'
    )
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}

    def script(sha: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(SCRIPTS / "check-release-sha.sh"), "img", sha, "name"],
            capture_output=True, text=True, env=env,
        )

    assert script(OTHER_SHA).returncode == 0
    assert script(SHA).returncode != 0


# --- 2. sanitised event -----------------------------------------------------------

def test_clean_event_passes(tmp_path: Path) -> None:
    write_request(tmp_path, safe_event())
    assert run(*event_args(tmp_path)).returncode == 0


def test_nothing_received_fails(tmp_path: Path) -> None:
    assert run(*event_args(tmp_path)).returncode != 0


def test_wrong_release_fails(tmp_path: Path) -> None:
    write_request(tmp_path, safe_event(release=OTHER_SHA))
    assert run(*event_args(tmp_path)).returncode != 0


def test_wrong_environment_fails(tmp_path: Path) -> None:
    write_request(tmp_path, safe_event(environment="prod"))
    assert run(*event_args(tmp_path)).returncode != 0


def test_event_arriving_twice_fails(tmp_path: Path) -> None:
    write_request(tmp_path, safe_event(), 1)
    write_request(tmp_path, safe_event(), 2)
    assert run(*event_args(tmp_path)).returncode != 0


@pytest.mark.parametrize(
    "leak",
    [
        {"logentry": {"message": f"login failed for {EMAIL}"}},  # allowed field, caught by value
        {"logentry": {"message": f"password is {PASSWORD}"}},
        {"extra": {"password": PASSWORD}},  # field outside the allow-list
        {"logentry": {"message": "contact someone@example.org"}},  # not a listed value
        {"exception": {"values": [{"type": "E", "stacktrace": {"frames": [
            {"filename": "/home/runner/app.py"}]}}]}},
        {"server_name": "host"},
    ],
    ids=["synthetic e-mail", "fake password", "extra field with password", "other e-mail", "home path", "extra field"],
)
def test_leaked_data_fails(tmp_path: Path, leak: dict) -> None:
    write_request(tmp_path, safe_event(**leak))
    result = run(*event_args(tmp_path))
    assert result.returncode != 0
    assert "FAIL" in result.stderr


def test_leak_outside_the_event_item_fails(tmp_path: Path) -> None:
    """The whole body is searched, not only the event: here it sits in another envelope item."""
    write_request(tmp_path, safe_event())
    body = tmp_path / "0001.body"
    body.write_bytes(body.read_bytes() + f"\n{{\"type\":\"x\"}}\n{PASSWORD}".encode())
    assert run(*event_args(tmp_path)).returncode != 0


# --- 3. server answers with Sentry down -------------------------------------------

def good_probe() -> dict:
    return {
        "errors": [],
        "health": {"status": 503, "body": '{"status":"auth_error"}', "seconds": 0.01},
        "unauthenticated_mcp": {"status": 401, "www_authenticate": "Bearer realm=x", "seconds": 0.02},
        "sentry_started": True,
        "sentry_flush_seconds": 0.5,
        "initialize": {"server_name": "ci-probe"},
        "tools": ["mail_list_folders"],
    }


def test_good_probe_passes() -> None:
    assert run("mcp", stdin=json.dumps(good_probe())).returncode == 0


@pytest.mark.parametrize(
    "change",
    [
        {"tools": []},
        {"tools": None},
        {"initialize": None},
        {"health": {"status": None}},
        {"unauthenticated_mcp": {"status": 500, "www_authenticate": "", "seconds": 0.1}},
        {"unauthenticated_mcp": {"status": 401, "www_authenticate": "", "seconds": 0.1}},
        {"unauthenticated_mcp": {"status": 401, "www_authenticate": "Bearer", "seconds": 30}},
        {"sentry_started": False},
        {"sentry_flush_seconds": 60},
        {"errors": ["in-memory MCP failed: TimeoutError"]},
    ],
    ids=["no tools", "tools null", "initialize failed", "no health answer", "mcp 500",
         "401 without header", "mcp too slow", "sentry not started", "flush hangs", "probe error"],
)
def test_failing_mcp_answer_fails(change: dict) -> None:
    result = run("mcp", stdin=json.dumps({**good_probe(), **change}))
    assert result.returncode != 0
    assert "FAIL" in result.stderr


def test_closed_container_without_output_fails() -> None:
    assert run("mcp", stdin="").returncode != 0
