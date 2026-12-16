"""GET /health/auth: does the configured mailbox login still work?

For an external monitor, not for MCP clients. Guarded by a shared HEALTH_TOKEN and
answers with fixed words only, never upstream text, tokens or account names.
"""

from __future__ import annotations

import asyncio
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
PROBE_TIMEOUT = 10.0  # seconds, for connect and for each read on the probe socket

NO_STORE = {"Cache-Control": "no-store"}

AUTH_OK = "auth_ok"
AUTH_EXPIRED = "auth_expired"
AUTH_ERROR = "auth_error"


async def check_imap_login(settings: Settings) -> str:
    """IMAP LOGIN + LOGOUT for the configured account, as one of the three states."""
    try:
        await ImapClient(settings).run(lambda _mailbox: None, folder=None, timeout=PROBE_TIMEOUT)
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
    refresh = asyncio.Lock()  # one upstream login at a time; waiters reuse its result

    def fresh() -> bool:
        return cached is not None and time.monotonic() - cached[0] < CACHE_SECONDS

    async def health_auth(request: Request) -> Response:
        nonlocal cached
        expected = settings.health_token
        if not expected:
            return JSONResponse({"status": AUTH_ERROR}, status_code=503, headers=NO_STORE)
        supplied = request.headers.get("x-health-token", "")
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            return Response(status_code=401, headers=NO_STORE)

        if not fresh():
            async with refresh:
                if not fresh():  # another request may have refreshed while this one waited
                    status = await check(settings)
                    cached = (time.monotonic(), status)  # age counts from completion
        assert cached is not None
        status = cached[1]
        return JSONResponse(
            {"status": status}, status_code=200 if status == AUTH_OK else 503, headers=NO_STORE
        )

    return health_auth
