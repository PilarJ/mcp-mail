"""Mock of the two GitHub API endpoints fastmcp's GitHubTokenVerifier calls.

Test-only. It accepts exactly one synthetic upstream token and answers a
synthetic user for it; every other token gets 401, as api.github.com does.
GET /__stats reports how often a token was accepted or rejected, so a CI check
can see that the server's verifier really asked.

Run standalone: mock_github.py PORT  (the token and login are the constants below).
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ACCEPTED_TOKEN = "ci-synthetic-upstream-token"
LOGIN = "ci-dummy-login"


class MockGitHub(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], accepted_token: str = ACCEPTED_TOKEN, login: str = LOGIN) -> None:
        super().__init__(address, Handler)
        self.accepted_token = accepted_token
        self.login = login
        self.lock = threading.Lock()
        self.stats = {"accepted": 0, "rejected": 0}


class Handler(BaseHTTPRequestHandler):
    server: MockGitHub

    def _send(self, status: int, payload: object, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/__stats":
            with self.server.lock:
                self._send(200, dict(self.server.stats))
            return
        if self.path not in ("/user", "/user/repos"):
            self._send(404, {"message": "Not Found"})
            return
        valid = self.headers.get("Authorization", "") == f"Bearer {self.server.accepted_token}"
        if self.path == "/user":
            with self.server.lock:
                self.server.stats["accepted" if valid else "rejected"] += 1
        if not valid:
            self._send(401, {"message": "Bad credentials"})
        elif self.path == "/user":
            self._send(200, {"id": 424242, "login": self.server.login, "name": "CI Dummy"})
        else:
            self._send(200, [], {"X-OAuth-Scopes": "user"})

    def log_message(self, format: str, *args: object) -> None:
        return None


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) == 2 else sys.exit(f"usage: {sys.argv[0]} PORT")
    MockGitHub(("127.0.0.1", port)).serve_forever()


if __name__ == "__main__":
    main()
