"""GET /health/auth: states, token guard, 60 s cache. The upstream is always a fake."""

from __future__ import annotations

import imaplib

import pytest
from imap_tools.errors import MailboxLoginError
from starlette.testclient import TestClient

from mail_mcp.server import build_server

from .support import make_settings

TOKEN = "health-secret"
HEADERS = {"X-Health-Token": TOKEN}
SECRETS = ("imap-password", "secret", TOKEN, "imap.example.org")


class _Box:
    """Stands in for imap_tools.MailBox; `outcome` is the exception login raises, if any."""

    outcome: Exception | None = None
    logins = 0
    logouts = 0

    def __init__(self, *_a: object, **_k: object) -> None:
        pass

    def login(self, *_a: object, **_k: object) -> "_Box":
        type(self).logins += 1
        if type(self).outcome is not None:
            raise type(self).outcome
        return self

    def __enter__(self) -> "_Box":
        return self

    def __exit__(self, *_: object) -> None:
        type(self).logouts += 1


@pytest.fixture
def box(monkeypatch):
    cls = type("Box", (_Box,), {"outcome": None, "logins": 0, "logouts": 0})
    monkeypatch.setattr("mail_mcp.imap.MailBox", cls)
    return cls


def client(tmp_path, **overrides: str) -> TestClient:
    app = build_server(make_settings(tmp_path, **overrides)).http_app()
    return TestClient(app)


def test_login_works_is_auth_ok(tmp_path, box):
    response = client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=HEADERS)
    assert response.status_code == 200
    assert "auth_ok" in response.text
    assert (box.logins, box.logouts) == (1, 1)


def test_rejected_login_is_auth_expired(tmp_path, box):
    box.outcome = MailboxLoginError(("NO", [b"AUTHENTICATIONFAILED for imap-password"]), "NO")
    response = client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=HEADERS)
    assert response.status_code == 503
    assert "auth_expired" in response.text


@pytest.mark.parametrize("error", [ConnectionRefusedError("imap.example.org"), imaplib.IMAP4.abort("x"), RuntimeError("boom")])
def test_other_failures_are_auth_error(tmp_path, box, error):
    box.outcome = error
    response = client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=HEADERS)
    assert response.status_code == 503
    assert "auth_error" in response.text


@pytest.mark.parametrize("headers", [{}, {"X-Health-Token": "wrong"}, {"X-Health-Token": ""}])
def test_missing_or_wrong_token_is_401_and_never_reaches_upstream(tmp_path, box, headers):
    response = client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=headers)
    assert response.status_code == 401
    assert response.text == ""
    assert box.logins == 0


@pytest.mark.parametrize("overrides", [{}, {"HEALTH_TOKEN": ""}])
@pytest.mark.parametrize("headers", [{}, {"X-Health-Token": ""}, HEADERS])
def test_unset_token_is_503_auth_error_never_open(tmp_path, box, overrides, headers):
    response = client(tmp_path, **overrides).get("/health/auth", headers=headers)
    assert response.status_code == 503
    assert "auth_error" in response.text
    assert box.logins == 0


def test_result_is_cached_for_60_seconds(tmp_path, box, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("mail_mcp.health.time.monotonic", lambda: now[0])
    c = client(tmp_path, HEALTH_TOKEN=TOKEN)
    for _ in range(3):
        assert c.get("/health/auth", headers=HEADERS).status_code == 200
    assert box.logins == 1
    now[0] += 61
    c.get("/health/auth", headers=HEADERS)
    assert box.logins == 2


def test_responses_leak_nothing(tmp_path, box):
    box.outcome = MailboxLoginError(("NO", [b"bad login for imap-password at imap.example.org"]), "NO")
    c = client(tmp_path, HEALTH_TOKEN=TOKEN)
    for response in (c.get("/health/auth", headers=HEADERS), c.get("/health/auth")):
        assert not any(s in response.text for s in SECRETS)
        assert not any(s in str(response.headers) for s in SECRETS)
