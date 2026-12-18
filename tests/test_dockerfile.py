"""Dockerfile guards for the Alpine base image (OS layer has no HIGH CVEs there).

Debian slim keeps unfixed HIGH advisories; Alpine does not. These checks fail if the
image drifts back to Debian-only tooling or leaves pip (and its vendored setuptools,
CVE-2025-47273) in the runtime image.
"""

from __future__ import annotations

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
