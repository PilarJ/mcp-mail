# Runs inside the test container (docker exec -i NAME python - < this file).
# Talks real HTTP to the server on 127.0.0.1:8000 (streamable HTTP, /mcp) and
# prints the facts as one JSON line; scripts/ci_checks.py httpauth decides.
# The tokens are synthetic ones minted by scripts/ci_server.py.
import http.client
import json
import os
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

PORT = int(os.environ.get("PORT", "8000"))
MOCK_PORT = int(os.environ.get("CI_MOCK_GITHUB_PORT", "8099"))
TOKENS_FILE = Path(os.environ.get("CI_TOKENS_FILE", "/tmp/ci-tokens.json"))
JSON_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

errors: list[str] = []
result: dict = {"errors": errors}


def request(method: str, port: int, path: str, payload: dict | None = None, headers: dict | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    started = time.monotonic()
    try:
        data = json.dumps(payload).encode() if payload is not None else None
        connection.request(method, path, body=data, headers=headers or {})
        response = connection.getresponse()
        body = response.read(100_000).decode("utf-8", "replace")
        return response, body, round(time.monotonic() - started, 3)
    finally:
        connection.close()


def rpc_message(response, body: str) -> dict:
    """The JSON-RPC message of a JSON or event-stream body ({} if there is none)."""
    if "text/event-stream" in response.getheader("Content-Type", ""):
        for line in body.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        return {}
    return json.loads(body) if body.strip() else {}


def rpc(token: str | None, payload: dict, session: str | None = None) -> dict:
    headers = dict(JSON_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if session:
        headers["Mcp-Session-Id"] = session
        headers["MCP-Protocol-Version"] = "2025-03-26"
    try:
        response, body, seconds = request("POST", PORT, "/mcp", payload, headers)
    except (OSError, http.client.HTTPException) as exc:
        return {"status": None, "seconds": None, "error": f"{type(exc).__name__}: {exc}"}
    answer = {
        "status": response.status,
        "seconds": seconds,
        "www_authenticate": response.getheader("WWW-Authenticate", ""),
        "session": response.getheader("Mcp-Session-Id"),
        "body": body[:300],
        "error": None,
    }
    try:
        message = rpc_message(response, body)
    except ValueError:
        message = {}
        if response.status == 200:
            answer["error"] = "200 with a body that is not JSON-RPC"
    answer["message"] = message
    if response.status == 200 and "error" in message:
        answer["error"] = message["error"]
    return answer


INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
               "clientInfo": {"name": "ci-http-auth", "version": "0"}},
}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}

# 1. Server up, tokens minted by the launcher.
for _ in range(90):
    try:
        response, _, _ = request("GET", PORT, "/health/auth")
        if TOKENS_FILE.exists():
            break
    except (OSError, http.client.HTTPException):
        pass
    time.sleep(1)
else:
    errors.append("server or token file not ready within 90 s")
    print(json.dumps(result))
    raise SystemExit(0)
tokens = json.loads(TOKENS_FILE.read_text())

# 2. Sentry must be down: its DSN points to a port nobody listens on.
dsn = urlsplit(os.environ.get("SENTRY_DSN", ""))
try:
    socket.create_connection((dsn.hostname, dsn.port), timeout=2).close()
    reachable = True
except (OSError, TypeError):
    reachable = False
result["sentry"] = {"host": dsn.hostname, "port": dsn.port, "reachable": reachable}

# 3. Authenticated initialize and tools/list over HTTP.
opened = rpc(tokens["good"], INITIALIZE)
initialize = {k: opened.get(k) for k in ("status", "seconds", "error")}
initialize["server_name"] = ((opened.get("message") or {}).get("result") or {}).get("serverInfo", {}).get("name")
session = opened.get("session")
if opened.get("status") == 200:
    rpc(tokens["good"], INITIALIZED, session)
listing = rpc(tokens["good"], TOOLS_LIST, session)
tools_list = {k: listing.get(k) for k in ("status", "seconds", "error")}
listed = ((listing.get("message") or {}).get("result") or {}).get("tools")
tools_list["tools"] = sorted(t.get("name", "") for t in listed) if isinstance(listed, list) else None
result["authenticated"] = {"initialize": initialize, "tools_list": tools_list}

# 4. The same two requests without a token and with wrong ones must be refused.
good = tokens["good"]
wrong = {
    "no_token": None,
    "garbage_token": "not-a-token",
    "tampered_token": good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB"),
    "upstream_rejected": tokens["upstream_rejected"],
}
refused = {}
for case, token in wrong.items():
    answers = {"initialize": rpc(token, INITIALIZE), "tools_list": rpc(token, TOOLS_LIST)}
    refused[case] = {
        method: {k: a.get(k) for k in ("status", "seconds", "www_authenticate", "body")}
        for method, a in answers.items()
    }
result["refused"] = refused

# 5. The mock GitHub was really asked by the server's verifier.
try:
    _, body, _ = request("GET", MOCK_PORT, "/__stats")
    result["mock_github"] = json.loads(body)
except (OSError, http.client.HTTPException, ValueError) as exc:
    errors.append(f"mock GitHub did not answer: {type(exc).__name__}")

print(json.dumps(result))
