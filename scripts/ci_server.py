"""Test-only launcher of the real server for the authenticated HTTP proof.

Copied into the image only by Dockerfile.test, never into the production image.
It starts mail_mcp.server.main() unchanged, with two differences from production:

* the GitHub token verifier talks to a mock GitHub (scripts/mock_github.py,
  started here on 127.0.0.1) instead of https://api.github.com, and any other
  host fails closed;
* two FastMCP access tokens are minted with the server's own provider and
  written to TOKENS_FILE for the probe: one whose upstream token the mock
  accepts, one whose upstream token it rejects.

JWT verification, the token store, the verifier call and the login allowlist
all run as in production. Synthetic values only.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import types
import uuid
from pathlib import Path

import httpx
from fastmcp.server.auth.oauth_proxy.models import JTIMapping, UpstreamTokenSet
from fastmcp.server.auth.providers import github as github_provider

import mock_github
from mail_mcp import server

MOCK_PORT = int(os.environ.get("CI_MOCK_GITHUB_PORT", "8099"))
TOKENS_FILE = Path(os.environ.get("CI_TOKENS_FILE", "/tmp/ci-tokens.json"))
CLIENT_ID = "ci-client"
REJECTED_UPSTREAM_TOKEN = "ci-synthetic-rejected-token"


class _ToMockGitHub(httpx.AsyncHTTPTransport):
    """Send api.github.com requests to the mock; refuse every other host."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "api.github.com":
            raise httpx.ConnectError(f"ci_server: blocked host {request.url.host}")
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=MOCK_PORT)
        return await super().handle_async_request(request)


class _MockGitHubClient(httpx.AsyncClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **{**kwargs, "transport": _ToMockGitHub()})


def patch_verifier() -> None:
    # A private copy of the httpx namespace, so only fastmcp's GitHub provider is affected.
    shim = types.ModuleType("httpx_to_mock_github")
    shim.__dict__.update(httpx.__dict__)
    shim.AsyncClient = _MockGitHubClient
    github_provider.httpx = shim


async def mint(provider, upstream_token: str) -> str:
    jti = uuid.uuid4().hex
    upstream_id = uuid.uuid4().hex
    now = time.time()
    await provider._upstream_token_store.put(
        key=upstream_id,
        value=UpstreamTokenSet(
            upstream_token_id=upstream_id, access_token=upstream_token, refresh_token=None,
            refresh_token_expires_at=None, expires_at=now + 3600, token_type="Bearer",
            scope="user", client_id=CLIENT_ID, created_at=now, raw_token_data={},
        ),
        ttl=3600,
    )
    await provider._jti_mapping_store.put(
        key=jti,
        value=JTIMapping(jti=jti, upstream_token_id=upstream_id, created_at=now),
        ttl=3600,
    )
    return provider.jwt_issuer.issue_access_token(
        client_id=CLIENT_ID, scopes=["user"], jti=jti, expires_in=3600
    )


def seed_tokens(provider) -> None:
    # get_routes() does this when the app starts, later than we need the issuer.
    provider.set_mcp_path("/mcp")

    async def both() -> dict[str, str]:
        return {
            "good": await mint(provider, mock_github.ACCEPTED_TOKEN),
            "upstream_rejected": await mint(provider, REJECTED_UPSTREAM_TOKEN),
        }

    tokens = asyncio.run(both())
    TOKENS_FILE.write_text(json.dumps(tokens))
    TOKENS_FILE.chmod(0o600)


def main() -> None:
    mock = mock_github.MockGitHub(("127.0.0.1", MOCK_PORT))
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    patch_verifier()

    real_build_server = server.build_server

    def build_and_seed(settings):
        mcp = real_build_server(settings)
        seed_tokens(mcp.auth)
        return mcp

    server.build_server = build_and_seed
    server.main()


if __name__ == "__main__":
    main()
