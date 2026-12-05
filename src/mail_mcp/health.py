"""GET /health/auth: does the configured mailbox login still work?

For an external monitor, not for MCP clients. Guarded by a shared HEALTH_TOKEN and
answers with fixed words only, never upstream text, tokens or account names.
"""

from __future__ import annotations

import hmac
import logging
import time
from typing import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .imap import ImapClient, MailError
from .settings import Settings

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60.0

AUTH_OK = "auth_ok"
AUTH_EXPIRED = "auth_expired"
AUTH_ERROR = "auth_error"


async def check_imap_login(settings: Settings) -> str:
    """IMAP LOGIN + LOGOUT for the configured account, as one of the three states."""
    try:
        await ImapClient(settings).run(lambda _mailbox: None)
    except MailError as exc:
        return AUTH_EXPIRED if exc.code == "imap_login_failed" else AUTH_ERROR
    except Exception:
        logger.warning("Health check failed unexpectedly")
        return AUTH_ERROR
    return AUTH_OK


def make_handler(
    settings: Settings,
    check: Callable[[Settings], Awaitable[str]] = check_imap_login,
) -> Callable[[Request], Awaitable[Response]]:
    cached: tuple[float, str] | None = None

    async def health_auth(request: Request) -> Response:
        nonlocal cached
        expected = settings.health_token
        if not expected:
            return JSONResponse({"status": AUTH_ERROR}, status_code=503)
        supplied = request.headers.get("x-health-token", "")
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            return Response(status_code=401)

        now = time.monotonic()
        if cached is None or now - cached[0] >= CACHE_SECONDS:
            cached = (now, await check(settings))
        status = cached[1]
        return JSONResponse({"status": status}, status_code=200 if status == AUTH_OK else 503)

    return health_auth
