"""GET /health/auth: states, token guard, 60 s cache. The upstream is always a fake."""

from __future__ import annotations

import asyncio
import imaplib
import socket
import threading
import time

import httpx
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
    login_delay = 0.0
    login_kwargs: dict = {}
    init_kwargs: dict = {}
    closed = 0

    def __init__(self, *_a: object, **k: object) -> None:
        type(self).init_kwargs = k
        self.client = self

    def shutdown(self) -> None:  # stands in for imaplib's hard close of the socket
        type(self).closed += 1

    def login(self, *_a: object, **k: object) -> "_Box":
        type(self).login_kwargs = k
        time.sleep(type(self).login_delay)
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
    cls = type("Box", (_Box,), {"outcome": None, "logins": 0, "logouts": 0, "closed": 0})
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


def test_concurrent_probes_with_empty_cache_log_in_once(tmp_path, box):
    box.login_delay = 0.3
    app = build_server(make_settings(tmp_path, HEALTH_TOKEN=TOKEN)).http_app()

    async def burst() -> list[int]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
            replies = await asyncio.gather(*(http.get("/health/auth", headers=HEADERS) for _ in range(5)))
        return [r.status_code for r in replies]

    assert asyncio.run(burst()) == [200] * 5
    assert box.logins == 1


def test_cache_age_counts_from_the_end_of_a_slow_probe(tmp_path, box, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("mail_mcp.health.time.monotonic", lambda: now[0])
    original = box.login

    def slow_login(self, *a, **k):
        now[0] += 50  # the upstream took 50 s
        return original(self, *a, **k)

    box.login = slow_login
    c = client(tmp_path, HEALTH_TOKEN=TOKEN)
    c.get("/health/auth", headers=HEADERS)
    now[0] += 20  # 70 s after the start, only 20 s after the result existed
    c.get("/health/auth", headers=HEADERS)
    assert box.logins == 1


def test_probe_has_finite_timeout_and_does_not_select_inbox(tmp_path, box):
    client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=HEADERS)
    timeout = box.init_kwargs.get("timeout")
    assert timeout is not None and 0 < timeout <= 30
    assert box.login_kwargs.get("initial_folder") is None


def test_failed_login_still_closes_the_connection(tmp_path, box):
    box.outcome = MailboxLoginError(("NO", [b"AUTHENTICATIONFAILED"]), "NO")
    client(tmp_path, HEALTH_TOKEN=TOKEN).get("/health/auth", headers=HEADERS)
    assert box.closed >= 1


def test_silent_server_gives_auth_error_within_timeout_and_socket_is_closed(tmp_path, monkeypatch):
    """Accepts, never answers. Real sockets: the probe must give up and hang up."""
    monkeypatch.setattr("mail_mcp.health.PROBE_TIMEOUT", 0.5)
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(5)
    seen: dict = {}

    def accept_and_stay_silent() -> None:
        conn, _ = server.accept()
        conn.settimeout(5)
        try:
            while conn.recv(4096):  # TLS hello arrives; we never reply
                pass
            seen["closed_by_client"] = True
        except OSError:
            seen["closed_by_client"] = False
        finally:
            conn.close()

    thread = threading.Thread(target=accept_and_stay_silent)
    thread.start()
    try:
        c = client(
            tmp_path, HEALTH_TOKEN=TOKEN, IMAP_HOST="127.0.0.1", IMAP_PORT=str(server.getsockname()[1])
        )
        started = time.monotonic()
        response = c.get("/health/auth", headers=HEADERS)
        elapsed = time.monotonic() - started
        thread.join(6)
    finally:
        server.close()
    assert response.status_code == 503 and "auth_error" in response.text
    assert elapsed < 3
    assert seen.get("closed_by_client") is True


def test_health_responses_are_never_cached_by_clients(tmp_path, box):
    c = client(tmp_path, HEALTH_TOKEN=TOKEN)
    for headers in (HEADERS, {}):
        assert c.get("/health/auth", headers=headers).headers["cache-control"] == "no-store"
    box.outcome = RuntimeError("x")
    assert c.get("/health/auth", headers=HEADERS).headers["cache-control"] == "no-store"
    assert client(tmp_path).get("/health/auth", headers=HEADERS).headers["cache-control"] == "no-store"
