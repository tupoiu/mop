"""Shared fixtures."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _server_log_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that starts the app must not write to the repo's logs/."""
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
