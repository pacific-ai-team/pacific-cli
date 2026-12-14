"""Files only their owner may read, replaced whole.

``credentials.json`` holds API keys and a run file holds a run's private key.
Both are written the same way, so neither is ever briefly readable by others
and neither is written into something another user left in its place.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from pacific_cli.config import (
    PACIFIC_CLI_STAGING_NAME_BYTES,
    PACIFIC_CLI_STAGING_SUFFIX,
)


class PacificCliFileService:
    """Writes a file its owner alone may read."""

    @staticmethod
    def replace(path: Path, *, text: str, mode: int) -> None:
        """Replace ``path`` with ``text`` atomically, created with ``mode``.

        The text is first written to a new file beside it, under a name nobody
        can have guessed and which must not exist: the directory may be one
        others write to, and a file or link left ready there is never written
        into. A write that fails leaves ``path`` as it was and no copy behind.
        The directory must exist.
        """
        staging = path.with_name(
            f".{path.name}.{secrets.token_hex(PACIFIC_CLI_STAGING_NAME_BYTES)}"
            f"{PACIFIC_CLI_STAGING_SUFFIX}"
        )
        descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(staging, path)
        finally:
            # Gone already once it is in place; a write that failed leaves no secret behind.
            staging.unlink(missing_ok=True)
