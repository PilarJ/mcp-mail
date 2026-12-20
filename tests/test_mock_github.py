"""scripts/mock_github.py accepts exactly one synthetic token and counts what it was asked."""

from __future__ import annotations

import http.client
import importlib.util
import json
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "mock_github.py"
spec = importlib.util.spec_from_file_location("mock_github", SCRIPT)
mock_github = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mock_github)


@pytest.fixture()
def port():
    server = mock_github.MockGitHub(("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def get(port: int, path: str, token: str | None = None) -> tuple[http.client.HTTPResponse, dict | list]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    connection.request("GET", path, headers=headers)
    response = connection.getresponse()
    body = json.loads(response.read())
    connection.close()
    return response, body


def test_accepted_token_gets_the_synthetic_user_and_scopes(port: int) -> None:
    response, user = get(port, "/user", mock_github.ACCEPTED_TOKEN)
    assert response.status == 200
    assert user["login"] == mock_github.LOGIN
    response, repos = get(port, "/user/repos", mock_github.ACCEPTED_TOKEN)
    assert response.status == 200 and repos == []
    assert response.getheader("X-OAuth-Scopes") == "user"


@pytest.mark.parametrize("token", [None, "", "wrong", mock_github.ACCEPTED_TOKEN + "x", "x" + mock_github.ACCEPTED_TOKEN])
@pytest.mark.parametrize("path", ["/user", "/user/repos"])
def test_any_other_token_is_rejected(port: int, token: str | None, path: str) -> None:
    response, body = get(port, path, token)
    assert response.status == 401
    assert "login" not in body


def test_unknown_path_is_404(port: int) -> None:
    assert get(port, "/orgs", mock_github.ACCEPTED_TOKEN)[0].status == 404


def test_stats_count_accepted_and_rejected_user_requests(port: int) -> None:
    assert get(port, "/__stats")[1] == {"accepted": 0, "rejected": 0}
    get(port, "/user", mock_github.ACCEPTED_TOKEN)
    get(port, "/user", "wrong")
    get(port, "/user", None)
    get(port, "/user/repos", mock_github.ACCEPTED_TOKEN)  # not counted
    assert get(port, "/__stats")[1] == {"accepted": 1, "rejected": 2}
