"""Opt-in error reporting to Sentry that carries no mail, personal data or secrets.

An event is rebuilt from a short list of safe fields rather than cleaned field
by field: whatever is not copied here (exception messages, log arguments,
request, user, local variables, breadcrumbs, host name) never leaves.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from typing import Any

import sentry_sdk
from sentry_sdk.integrations.atexit import AtexitIntegration
from sentry_sdk.integrations.excepthook import ExcepthookIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.threading import ThreadingIntegration

from .settings import Settings

logger = logging.getLogger(__name__)

ENVIRONMENTS = ("prod", "testing")
MAX_PER_HOUR = 10
HOUR = 3600
# A client going away mid-request is not a fault of the server.
IGNORED_ERRORS = ["starlette.requests.ClientDisconnect", "anyio.ClosedResourceError"]

_EVENT_KEYS = ("event_id", "timestamp", "platform", "level", "logger", "release", "environment", "sdk")
_FRAME_KEYS = ("filename", "module", "function", "lineno", "colno", "in_app")
_EMAIL = re.compile(r"[^\s<>()\"',;:=]+@[^\s<>()\"',;:=]+")
_SECRET = re.compile(
    r"(?i)(authorization|cookie|passw(?:or)?d|pass|token|secret|key)(\s*[=:]\s*|\s+is\s+)[^\n]+"
)


def _scrub_text(text: str) -> str:
    return _SECRET.sub(r"\1\2[removed]", _EMAIL.sub("[email]", text))


def _frames(stacktrace: dict[str, Any]) -> dict[str, Any]:
    return {
        "frames": [
            {key: frame[key] for key in _FRAME_KEYS if key in frame}
            for frame in stacktrace.get("frames", [])
        ]
    }


def _exception(value: dict[str, Any]) -> dict[str, Any]:
    clean = {key: value[key] for key in ("type", "module") if key in value}
    if mechanism := value.get("mechanism"):
        clean["mechanism"] = {k: mechanism[k] for k in ("type", "handled") if k in mechanism}
    if stacktrace := value.get("stacktrace"):
        clean["stacktrace"] = _frames(stacktrace)
    return clean


def scrub_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """The safe part of an event, or None when nothing useful would remain."""
    clean = {key: event[key] for key in _EVENT_KEYS if key in event}

    if values := (event.get("exception") or {}).get("values"):
        clean["exception"] = {"values": [_exception(value) for value in values]}

    # Only our own log templates are known to hold no data; libraries build
    # theirs with f-strings.
    template = (event.get("logentry") or {}).get("message")
    if template and str(event.get("logger", "")).startswith("mail_mcp"):
        clean["logentry"] = {"message": _scrub_text(template)}

    if "exception" not in clean and "logentry" not in clean:
        return None
    return clean


def drop_breadcrumb(crumb: dict[str, Any], hint: dict[str, Any]) -> None:
    return None


def _fingerprint(event: dict[str, Any]) -> tuple:
    values = (event.get("exception") or {}).get("values", [])
    where = tuple(
        (value.get("type"), frame.get("module"), frame.get("lineno"))
        for value in values
        for frame in (value.get("stacktrace") or {}).get("frames", [])[-1:] or [{}]
    )
    return (event.get("logger"), (event.get("logentry") or {}).get("message"), where)


class _HourlyLimit:
    """Lets the same error through at most MAX_PER_HOUR times in any hour."""

    def __init__(self) -> None:
        self._sent: dict[tuple, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: tuple) -> bool:
        now = time.monotonic()
        with self._lock:
            times = self._sent.setdefault(key, deque())
            while times and now - times[0] >= HOUR:
                times.popleft()
            if len(times) >= MAX_PER_HOUR:
                return False
            times.append(now)
            return True


def init(settings: Settings, transport: Any = None) -> bool:
    """Start reporting if this is a deployment that asked for it."""
    dsn = settings.sentry_dsn.strip()
    environment = settings.sentry_environment.strip()
    if not dsn:
        return False
    if environment not in ENVIRONMENTS:
        logger.warning("Sentry is off: SENTRY_ENVIRONMENT must be one of %s", ", ".join(ENVIRONMENTS))
        return False

    try:
        sentry_sdk.utils.Dsn(dsn)
    except sentry_sdk.utils.BadDsn:
        # Reporting is optional; a typo here must not take the mailbox down.
        logger.warning("Sentry is off: SENTRY_DSN is not a valid DSN")
        return False

    limit = _HourlyLimit()
    instance = settings.sentry_instance.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", instance):
        instance = ""

    def before_send(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
        clean = scrub_event(event)
        if clean is None or not limit.allow(_fingerprint(clean)):
            return None
        if instance:
            clean["tags"] = {"instance": instance}
        return clean

    release = settings.sentry_release.strip()
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release if re.fullmatch(r"[0-9a-f]{7,40}", release) else "",
        server_name="",
        transport=transport,
        # Only these: the web, HTTP client and MCP integrations the SDK would
        # add by itself record requests and tool arguments.
        default_integrations=False,
        auto_enabling_integrations=False,
        integrations=[
            LoggingIntegration(level=None, event_level=logging.ERROR),
            ExcepthookIntegration(),
            ThreadingIntegration(),
            AtexitIntegration(),
        ],
        # The SDK 3 replacement for send_default_pii=False and friends.
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "stack_frame_variables": False,
            "frame_context_lines": 0,
        },
        max_request_body_size="never",
        max_breadcrumbs=0,
        before_breadcrumb=drop_breadcrumb,
        before_send=before_send,
        ignore_errors=IGNORED_ERRORS,
        # Errors only (free plan): tracing and profiling stay unset.
        auto_session_tracking=False,
        send_client_reports=False,
        spotlight=False,
    )
    return True
