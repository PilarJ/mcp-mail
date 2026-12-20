"""Dockerfile guards for the Alpine base image (OS layer has no HIGH CVEs there).

Debian slim keeps unfixed HIGH advisories; Alpine does not. These checks fail if the
image drifts back to Debian-only tooling or leaves pip (and its vendored setuptools,
CVE-2025-47273) in the runtime image.
"""

from __future__ import annotations

import re
from pathlib import Path

DOCKERFILE = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()


def test_base_image_is_alpine() -> None:
    from_lines = [ln for ln in DOCKERFILE.splitlines() if ln.startswith("FROM ")]
    assert from_lines and all(ln.endswith("-alpine") for ln in from_lines)


def test_pip_removed_after_install() -> None:
    assert "pip install --no-cache-dir . && pip uninstall -y pip" in DOCKERFILE


def test_user_created_with_alpine_tools() -> None:
    assert "groupadd" not in DOCKERFILE and "useradd" not in DOCKERFILE
    assert "addgroup -S -g 10001 app" in DOCKERFILE
    assert "adduser -S -u 10001 -G app -H -s /sbin/nologin app" in DOCKERFILE


README = (Path(__file__).resolve().parent.parent / "README.md").read_text()


def _rollback_section() -> str:
    marker = "### Rollback"
    assert marker in README, "README needs a '### Rollback' section"
    section = README.split(marker, 1)[1]
    return section.split("\n#", 1)[0]


def test_readme_rollback_names_both_valid_options() -> None:
    section = _rollback_section().lower()
    assert "previous image" in section
    assert "complete previous dockerfile" in section
    assert "867c12f" in section  # parent of the Alpine switch (PR #34)


def test_readme_rollback_rejects_from_line_only() -> None:
    section = _rollback_section().lower()
    assert "only the `from` line" in section
    assert "not a valid rollback" in section
    assert "addgroup" in section and "glibc" in section


def _rollback_commands() -> list[str]:
    """Shell commands from the fenced blocks of the rollback section, in order."""
    blocks = re.findall(r"```bash\n(.*?)```", _rollback_section(), re.DOTALL)
    lines = "\n".join(blocks).replace("\\\n", " ").splitlines()
    return [" ".join(ln.split()) for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def test_readme_rollback_makes_no_broken_claims() -> None:
    section = _rollback_section()
    assert "git revert" not in section  # conflicts with the files that document the rollback
    assert "nologin" not in section  # /sbin/nologin exists on merged-/usr Debian


def test_readme_rollback_warns_about_alpine_tests() -> None:
    assert "tests/test_dockerfile.py" in _rollback_section()


def test_readme_rollback_tags_previous_image_before_rebuild() -> None:
    commands = _rollback_commands()
    tag = commands.index("docker tag mcp-mail mcp-mail:previous")
    assert tag < commands.index("docker build -t mcp-mail .")
    assert "image id" in _rollback_section().lower()  # local builds have no repo digest


def test_readme_rollback_removes_container_before_each_run() -> None:
    """Every `docker run` reuses the Setup name, so the old container must be gone first."""
    commands = _rollback_commands()
    setup = README.split("### 3. Run", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    setup_run = " ".join(setup.replace("\\\n", " ").split("docker run", 1)[1].split())
    runs = [i for i, cmd in enumerate(commands) if cmd.startswith("docker run")]
    assert len(runs) == 2  # previous image and rebuilt old Dockerfile
    for i in runs:
        assert commands[i - 2 : i] == ["docker stop mcp-mail-info", "docker rm mcp-mail-info"]
        assert commands[i].removeprefix("docker run ").removesuffix(":previous") == setup_run
