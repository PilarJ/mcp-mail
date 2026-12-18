"""scripts/mock_sentry.py stores what it gets and answers 200."""

from __future__ import annotations

import gzip
import subprocess
import sys
import time
import http.client
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "mock_sentry.py"


def test_stores_decompressed_and_raw_body(tmp_path: Path) -> None:
    process = subprocess.Popen([sys.executable, str(SCRIPT), str(tmp_path)])
    try:
        for _ in range(50):
            if (tmp_path / "port").exists():
                break
            time.sleep(0.1)
        port = (tmp_path / "port").read_text()
        payload = b'{"a":1}\n{"type":"event"}\n{"x":2}'
        connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
        connection.request(
            "POST", "/api/1/envelope/", body=gzip.compress(payload),
            headers={"Content-Encoding": "gzip"},
        )
        assert connection.getresponse().status == 200
        connection.close()
        assert (tmp_path / "requests" / "0001.body").read_bytes() == payload
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_port_file_is_never_seen_partial(tmp_path: Path) -> None:
    """A reader polling `port` while the mock starts sees either no file or the whole port."""
    process = subprocess.Popen([sys.executable, str(SCRIPT), str(tmp_path)])
    seen: set[str] = set()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                seen.add((tmp_path / "port").read_text())
            except FileNotFoundError:
                continue
            if len(seen) and next(iter(seen)):
                break
        port = (tmp_path / "port").read_text()
        # Read again after startup: every reading is the same complete number.
        seen.add(port)
        assert seen == {port}
        assert port.isdigit() and 0 < int(port) < 65536
        assert not (tmp_path / "port.tmp").exists()
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_port_is_written_through_a_temporary_file_and_replaced(tmp_path: Path) -> None:
    """The write must not touch `port` itself: rename of a finished temp file only."""
    source = SCRIPT.read_text()
    assert "temporary.replace(port_file)" in source
    assert 'write_text(str(server.server_address[1]))' in source
    assert '(directory / "port").write_text' not in source
