"""AUTH_MODE=external: accept tokens from the shared authorization server.

This server issues nothing itself then. It verifies RS256 JWTs of AUTH_ISSUER
and points clients there through RFC 9728 protected resource metadata.
"""

from __future__ import annotations

import logging
import re

import httpx
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import AccessToken, JWTVerifier, RemoteAuthProvider
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

logger = logging.getLogger(__name__)

# GitHub's numeric ID never changes; a login can be renamed and then taken by
# someone else. ASCII digits, no leading zero: one spelling per account.
_SUBJECT = re.compile(r"github:[1-9][0-9]*", re.ASCII)


def parse_subjects(raw: str) -> frozenset[str]:
    entries = [item.strip() for item in raw.split(",") if item.strip()]
    if not entries or not all(_SUBJECT.fullmatch(entry) for entry in entries):
        raise ValueError(
            "AUTH_MODE=external needs ALLOWED_SUBJECTS: comma-separated "
            f"github:<numeric id> entries, got {raw!r}."
        )
    return frozenset(entries)


class SharedIssuerVerifier(JWTVerifier):
    """JWTVerifier that also requires `exp` and records whose token it is."""

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = await super().load_access_token(token)
        if access is None:
            return None
        if type((access.claims or {}).get("exp")) not in (int, float):
            logger.warning("Rejected token without exp")
            return None
        # The MCP SDK ties a session to its owner by this field; FastMCP leaves it empty.
        return access.model_copy(update={"subject": access.claims.get("sub")})


def build_auth(
    issuer: str, base_url: str, name: str, http_client: httpx.AsyncClient | None = None
) -> RemoteAuthProvider:
    return RemoteAuthProvider(
        token_verifier=SharedIssuerVerifier(
            jwks_uri=f"{issuer}/jwks.json",
            issuer=issuer,
            # Tokens are bound to one server: one minted for another fails here.
            audience=f"{base_url}/mcp",
            algorithm="RS256",
            base_url=base_url,
            http_client=http_client,
        ),
        authorization_servers=[issuer],
        base_url=base_url,
        resource_name=name,
    )


class SubjectAllowlistMiddleware(Middleware):
    """Reject every message from an account outside ALLOWED_SUBJECTS."""

    def __init__(self, allowed_subjects: frozenset[str]) -> None:
        self._allowed = allowed_subjects

    async def on_message(self, context: MiddlewareContext, call_next):
        token = get_access_token()
        if token is None:
            raise AuthorizationError("Not authenticated.")
        subject = (token.claims or {}).get("sub")
        if not isinstance(subject, str) or subject not in self._allowed:
            logger.warning("Denied subject: %r", subject)
            raise AuthorizationError("This account is not allowed to use this server.")
        return await call_next(context)
