"""Where the paired tests find pacific-server's files: the paired server ref, as a directory.

The paired CI job copies them with ``scripts/paired_server_files.py`` (the
paired ref, or a ``PACIFIC_SERVER_DIR`` working tree) and points
``PACIFIC_SERVER_DIR`` at the copy. A run without it skips the paired tests,
unless ``PACIFIC_CLI_PAIRED_REQUIRED`` says it must not: then a missing server
is a failure, so the paired job can never pass by skipping.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

SERVER_DIR_ENV = "PACIFIC_SERVER_DIR"
PAIRED_REQUIRED_ENV = "PACIFIC_CLI_PAIRED_REQUIRED"


def paired_server_path(relative: str) -> Path:
    """``relative`` in the paired pacific-server; skips, or fails when required, without one."""
    root = os.environ.get(SERVER_DIR_ENV)
    if not root:
        message = (
            f"set {SERVER_DIR_ENV} to a pacific-server checkout (or the copy "
            "scripts/paired_server_files.py writes) to run the paired tests"
        )
        if os.environ.get(PAIRED_REQUIRED_ENV):
            pytest.fail(message)
        pytest.skip(message)
    path = Path(root) / relative
    if not path.exists():
        pytest.fail(f"{relative} is not in the paired server at {root}")
    return path
