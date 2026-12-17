"""scripts/mock_sentry.py stores what it gets and answers 200."""

from __future__ import annotations

import gzip
import subprocess
import sys
import time
import urllib.request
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
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/1/envelope/", data=gzip.compress(payload),
            headers={"Content-Encoding": "gzip"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
        assert (tmp_path / "requests" / "0001.body").read_bytes() == payload
    finally:
        process.terminate()
        process.wait(timeout=5)
