"""AUTH_MODE=external: only tokens of the shared authorization server get in."""

import time

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from starlette.testclient import TestClient

from mail_mcp.server import build_server
from mail_mcp.settings import Settings

ISSUER = "https://auth.test"
BASE = "https://mcp-mail.test"
KEY, OTHER_KEY = RSAKey.generate_key(2048), RSAKey.generate_key(2048)
SERVER = dict(
    BASE_URL=BASE, MAILBOX_LABEL="a@example.test", IMAP_HOST="x", IMAP_USER="x", IMAP_PASS="x",
    SMTP_HOST="x", SMTP_USER="x", SMTP_PASS="x",
)
EXTERNAL = dict(SERVER, AUTH_MODE="external", AUTH_ISSUER=ISSUER, ALLOWED_SUBJECTS="github:1001")
INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "t", "version": "0"}},
}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env
    for name in ("AUTH_MODE", "AUTH_ISSUER", "ALLOWED_SUBJECTS", "ALLOWED_GITHUB_LOGINS",
                 "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def jwks_requests():
    return []


@pytest.fixture
def client(tmp_path, jwks_requests):
    def jwks(request):
        jwks_requests.append(str(request.url))
        public = KEY.as_dict(private=False) | {"kid": KEY.thumbprint(), "use": "sig", "alg": "RS256"}
        return httpx.Response(200, json={"keys": [public]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(jwks))
    settings = Settings(**EXTERNAL, DATA_DIR=str(tmp_path))
    with TestClient(build_server(settings, http_client=http).http_app(), base_url=BASE) as test_client:
        yield test_client


def token(key=KEY, drop=(), **claims):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": f"{BASE}/mcp", "sub": "github:1001",
              "github_login": "alice", "iat": now, "exp": now + 600} | claims
    for name in drop:
        del claims[name]
    return jwt.encode({"alg": "RS256", "kid": key.thumbprint()}, claims, key)


def initialize(client, bearer=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    return client.post("/mcp", json=INIT, headers=headers)


def test_allowed_account_gets_in_whatever_its_login_is_now(client, jwks_requests):
    response = initialize(client, token(github_login="renamed"))
    assert response.status_code == 200 and "serverInfo" in response.text
    assert set(jwks_requests) == {f"{ISSUER}/jwks.json"}


@pytest.mark.parametrize("bad", [
    {"aud": "https://mcp-other.test/mcp"},  # minted for another server
    {"iss": "https://evil.test"},
    {"exp": 1},
    {"key": OTHER_KEY},  # forged
    {"drop": ("exp",)},
    {"drop": ("aud",)},
    {"drop": ("iss",)},
])
def test_invalid_token_is_refused(client, bad):
    assert initialize(client, token(**bad)).status_code == 401


@pytest.mark.parametrize("bad", [
    {"sub": "github:2002"},  # another account, even if it took over the login
    {"sub": "alice"},
    {"sub": "google:1001"},
    {"drop": ("sub",)},
])
def test_other_account_is_refused(client, bad):
    response = initialize(client, token(**bad))
    # MCP reports the denial as a JSON-RPC error inside a 200 response.
    assert '"error"' in response.text and "serverInfo" not in response.text


def test_session_belongs_to_the_account_that_opened_it(client):
    session = initialize(client, token(client_id="shared")).headers["mcp-session-id"]

    def end_session(sub):
        return client.delete("/mcp", headers={
            "Authorization": f"Bearer {token(client_id='shared', sub=sub)}",
            "Accept": "application/json, text/event-stream", "Mcp-Session-Id": session,
        }).status_code

    assert end_session("github:2002") == 404
    assert end_session("github:1001") == 200


def test_without_token_the_client_is_sent_to_the_shared_server(client):
    response = initialize(client)
    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]
    metadata = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert metadata["resource"] == f"{BASE}/mcp"
    assert [s.rstrip("/") for s in metadata["authorization_servers"]] == [ISSUER]


@pytest.mark.parametrize("override", [
    {"ALLOWED_SUBJECTS": ""},
    {"ALLOWED_SUBJECTS": "alice"},
    {"ALLOWED_SUBJECTS": "github:1001,github:bob"},
    {"ALLOWED_SUBJECTS": "github:01001"},
    {"AUTH_ISSUER": ""},
    {"AUTH_ISSUER": "http://auth.test"},
    {"AUTH_MODE": "externl"},
])
def test_bad_configuration_stops_the_start(override):
    with pytest.raises(ValueError):
        Settings(**EXTERNAL | override)


def test_own_github_login_stays_the_default():
    with pytest.raises(ValueError, match="GITHUB_CLIENT_ID"):
        Settings(**SERVER)
    settings = Settings(**SERVER, GITHUB_CLIENT_ID="x", GITHUB_CLIENT_SECRET="x")
    assert settings.auth_mode == "proxy"
    http = None
    assert type(build_server(settings, http_client=http).auth).__name__ == "GitHubProvider"
