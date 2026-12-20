#!/usr/bin/env python3
"""Mock Sentry for the CI checks: stores every request body and answers 200.

Usage: mock_sentry.py DIR
Binds 127.0.0.1 on a free port and writes the port number to DIR/port once it
listens. Each request is saved as DIR/requests/NNNN.raw (as received) and
NNNN.body (gzip removed). Stdlib only; stop it with the PID the caller recorded.
"""

from __future__ import annotations

import gzip
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

directory = Path(sys.argv[1]) if len(sys.argv) == 2 else sys.exit(f"usage: {sys.argv[0]} DIR")
requests_dir = directory / "requests"
requests_dir.mkdir(parents=True, exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = raw
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(raw)
        number = len(list(requests_dir.glob("*.raw"))) + 1
        (requests_dir / f"{number:04d}.raw").write_bytes(raw)
        (requests_dir / f"{number:04d}.body").write_bytes(body)
        print(f"request {number}: POST {self.path} {len(raw)} bytes", flush=True)
        reply = b'{"id": "00000000000000000000000000000000"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: object) -> None:
        return None


server = HTTPServer(("127.0.0.1", 0), Handler)
# Written atomically: a reader polling for the file must never see a partial port.
port_file = directory / "port"
temporary = directory / "port.tmp"
temporary.write_text(str(server.server_address[1]))
temporary.replace(port_file)
server.serve_forever()
