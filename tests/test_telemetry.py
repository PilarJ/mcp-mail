"""Sentry reporting: off by default, and nothing personal or secret ever leaves."""

from __future__ import annotations

import json
import logging

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from mail_mcp import telemetry

from .support import make_settings

DSN = "https://publickey@sentry.invalid/1"
SHA = "0123456789abcdef0123456789abcdef01234567"
SECRETS = (
    "alice@example.org",
    "hunter2-password",
    "ghp_sampletoken123",
    "session=cookievalue",
    "Bearer abc.def.ghi",
    "Quarterly figures subject",
)


class Capture(Transport):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []
        self.item_types: list[str] = []

    def capture_envelope(self, envelope) -> None:
        for item in envelope.items:
            self.item_types.append(item.type)
            if item.type == "event":
                self.sent.append(item.payload.json)


@pytest.fixture
def capture():
    transport = Capture()
    yield transport
    sentry_sdk.get_global_scope().set_client(None)


def configured(tmp_path, **overrides):
    values = {"SENTRY_DSN": DSN, "SENTRY_ENVIRONMENT": "testing", "SENTRY_RELEASE": SHA}
    return make_settings(tmp_path, **{**values, **overrides})


def fail(message: str) -> None:
    password = SECRETS[1]  # a local variable that must not be sent
    raise RuntimeError(f"{message} {password[:0]}")


def log_failure(logger_name: str = "mail_mcp.test") -> None:
    try:
        fail(" ".join(SECRETS))
    except RuntimeError:
        logging.getLogger(logger_name).exception("Operation failed for %s", SECRETS[0])


@pytest.mark.parametrize(
    "overrides",
    [
        {"SENTRY_DSN": ""},
        {"SENTRY_ENVIRONMENT": ""},
        {"SENTRY_ENVIRONMENT": "local"},
        {"SENTRY_ENVIRONMENT": "ci"},
        {"SENTRY_DSN": "not a dsn"},
    ],
)
def test_stays_off_without_dsn_and_a_deployed_environment(tmp_path, capture, overrides):
    assert telemetry.init(configured(tmp_path, **overrides), transport=capture) is False
    log_failure()
    assert capture.sent == []


def test_default_settings_leave_sentry_off(tmp_path, monkeypatch):
    for name in ("SENTRY_DSN", "SENTRY_ENVIRONMENT", "SENTRY_RELEASE", "SENTRY_INSTANCE"):
        monkeypatch.delenv(name, raising=False)
    assert telemetry.init(make_settings(tmp_path)) is False


def test_sample_event_is_stripped_of_personal_data_and_secrets():
    address, password, token, cookie, authorization, subject = SECRETS
    event = {
        "event_id": "a" * 32,
        "level": "error",
        "logger": "mail_mcp.test",
        "release": SHA,
        "environment": "testing",
        "server_name": "private-host",
        "message": subject,
        "logentry": {
            "message": f"Failed for {address} token={token} password: {password}",
            "formatted": subject,
            "params": [address],
        },
        "request": {
            "headers": {"Authorization": authorization, "Cookie": cookie},
            "cookies": cookie,
            "data": {"subject": subject, "password": password},
            "query_string": f"token={token}",
        },
        "user": {"email": address},
        "extra": {"sys.argv": [token]},
        "contexts": {"tool": {"arguments": subject}},
        "breadcrumbs": {"values": [{"message": subject}]},
        "modules": {"x": "1"},
        "tags": {"instance": "box-a", "to": address},
        "exception": {
            "values": [
                {
                    "type": "RuntimeError",
                    "value": subject,
                    "stacktrace": {
                        "frames": [
                            {
                                "function": "fail",
                                "lineno": 3,
                                "vars": {"password": password},
                                "context_line": token,
                                "abs_path": f"/home/{address}/x.py",
                            }
                        ]
                    },
                }
            ]
        },
    }

    clean = telemetry.scrub_event(event)

    dumped = json.dumps(clean)
    for secret in (*SECRETS, "private-host", "Authorization", "Cookie"):
        assert secret not in dumped
    assert clean["release"] == SHA
    assert "tags" not in clean
    assert clean["exception"]["values"][0]["type"] == "RuntimeError"
    assert clean["exception"]["values"][0]["stacktrace"]["frames"] == [
        {"function": "fail", "lineno": 3}
    ]


def test_breadcrumbs_are_dropped():
    assert telemetry.drop_breadcrumb({"message": SECRETS[0]}, {}) is None


def test_real_sdk_sends_only_the_scrubbed_error(tmp_path, capture):
    assert telemetry.init(configured(tmp_path, SENTRY_INSTANCE="box-a"), transport=capture)
    logging.getLogger("mail_mcp.test").warning("breadcrumb %s", SECRETS[0])
    log_failure()
    sentry_sdk.flush()

    [event] = capture.sent
    dumped = json.dumps(event)
    for secret in SECRETS:
        assert secret not in dumped
    assert (event["environment"], event["release"]) == ("testing", SHA)
    assert event["tags"] == {"instance": "box-a"}
    assert event["logentry"] == {"message": "Operation failed for %s"}
    assert "breadcrumbs" not in event
    assert all("vars" not in f for f in event["exception"]["values"][0]["stacktrace"]["frames"])
    assert capture.item_types == ["event"]

    options = sentry_sdk.get_client().options
    assert options["traces_sample_rate"] is None
    assert options["profile_session_sample_rate"] is None
    assert options["auto_session_tracking"] is False


@pytest.mark.parametrize("instance", ["alice@example.org", "mail.example.org", "x" * 40])
def test_instance_tag_that_could_be_personal_is_not_sent(tmp_path, capture, instance):
    telemetry.init(configured(tmp_path, SENTRY_INSTANCE=instance), transport=capture)
    log_failure()
    assert "tags" not in capture.sent[0]


def test_third_party_log_text_is_not_sent(tmp_path, capture):
    telemetry.init(configured(tmp_path), transport=capture)
    log_failure("fastmcp.server.server")
    # What FastMCP logs for an expected refusal: no exception, only text.
    logging.getLogger("fastmcp.server.server").error(f"Error calling tool {SECRETS[5]!r}")

    [event] = capture.sent
    assert "logentry" not in event
    assert SECRETS[5] not in json.dumps(event)


def test_same_error_is_sent_at_most_ten_times_an_hour(tmp_path, capture, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(telemetry.time, "monotonic", lambda: now[0])
    telemetry.init(configured(tmp_path), transport=capture)

    for _ in range(25):
        log_failure()
    assert len(capture.sent) == 10

    logging.getLogger("mail_mcp.test").error("A different error")
    assert len(capture.sent) == 11

    now[0] += 3601
    log_failure()
    assert len(capture.sent) == 12


def test_client_disconnects_are_ignored(tmp_path, capture):
    from starlette.requests import ClientDisconnect

    telemetry.init(configured(tmp_path), transport=capture)
    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
    assert capture.sent == []
