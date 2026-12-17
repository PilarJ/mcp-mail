# Runs inside the started server container (docker exec -i NAME python - < this file).
# Only collects facts and prints them as one JSON line; scripts/ci_checks.py
# decides pass or fail. SENTRY_DSN of the container points to a closed port.
import asyncio
import json
import os
import time
import urllib.error
import urllib.request

import sentry_sdk
from fastmcp import Client, FastMCP

from mail_mcp import telemetry, tools
from mail_mcp.settings import load_settings

BASE = "http://127.0.0.1:" + os.environ.get("PORT", "8000")
errors: list[str] = []
result: dict = {"errors": errors, "tools": [], "initialize": None}


def http(method: str, path: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    request = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status, answer = response.status, response.headers
            body = response.read(500).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, answer, body = exc.code, exc.headers, exc.read(500).decode("utf-8", "replace")
    return {
        "status": status,
        "www_authenticate": answer.get("WWW-Authenticate", ""),
        "body": body,
        "seconds": round(time.monotonic() - started, 3),
    }


# 1. The real server is up (it may need a moment to start) and answers HTTP.
result["health"] = {"status": None}
for _ in range(60):
    try:
        result["health"] = http("GET", "/health/auth")
        break
    except OSError:
        time.sleep(1)
else:
    errors.append("server did not answer GET /health/auth within 60 s")

# 2. Without a GitHub token /mcp must refuse quickly, not hang.
initialize = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "ci-probe", "version": "0"},
    },
}
try:
    result["unauthenticated_mcp"] = http(
        "POST",
        "/mcp",
        json.dumps(initialize).encode(),
        {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
except OSError as exc:
    errors.append(f"POST /mcp failed: {type(exc).__name__}")


# 3. initialize + tools/list over fastmcp's in-memory transport with the real
# tools.register, while Sentry is started against the unreachable DSN.
async def in_memory() -> None:
    settings = load_settings()
    started = telemetry.init(settings)
    try:
        raise RuntimeError("ci probe")
    except RuntimeError:
        sentry_sdk.capture_exception()  # a send to the closed port is attempted
    flushed = time.monotonic()
    sentry_sdk.flush(timeout=10)
    result["sentry_started"] = started
    result["sentry_flush_seconds"] = round(time.monotonic() - flushed, 3)
    mcp = FastMCP("ci-probe")
    tools.register(mcp, settings)
    async with Client(mcp) as client:
        info = client.initialize_result.serverInfo
        result["initialize"] = {"server_name": info.name}
        result["tools"] = sorted(tool.name for tool in await client.list_tools())


try:
    asyncio.run(asyncio.wait_for(in_memory(), timeout=60))
except Exception as exc:
    errors.append(f"in-memory MCP failed: {type(exc).__name__}: {exc}")

print(json.dumps(result))
