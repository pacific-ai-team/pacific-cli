"""Where a saved agent run lives: one owner-only file, which holds the run's private key."""

from __future__ import annotations

import os
import secrets
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_DIR_MODE,
    PACIFIC_CLI_AGENT_RUN_DIR_NAME,
    PACIFIC_CLI_AGENT_RUN_ENVIRONMENT_FILE_STEM,
    PACIFIC_CLI_AGENT_RUN_FILE_MODE,
    PACIFIC_CLI_AGENT_RUN_FILE_SUFFIX,
    PACIFIC_CLI_AGENT_RUN_LOCK_SUFFIX,
    PACIFIC_CLI_AGENT_RUN_STAGING_NAME_BYTES,
    PACIFIC_CLI_AGENT_RUN_STAGING_SUFFIX,
)
from pacific_cli.agent_run.types import PacificCliAgentRunSavedRun
from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.types import PacificCliError, PacificCliProfileName


class PacificCliAgentRunStore:
    """Reads, replaces and deletes one run file.

    The file is created owner-only (``0600``) and every directory this makes
    for it is too (``0700``): whoever can read the file can act as the run
    until its identity token lapses.
    """

    def __init__(self, path: Path, *, lock_timeout: timedelta) -> None:
        self._path = path
        self._lock_timeout = lock_timeout
        # One lock object per store, so a save inside a held block re-enters it
        # rather than waiting on itself.
        self._lock = FileLock(
            path.with_name(f"{path.name}{PACIFIC_CLI_AGENT_RUN_LOCK_SUFFIX}"),
            timeout=lock_timeout.total_seconds(),
        )

    @classmethod
    def for_profile(
        cls, name: PacificCliProfileName | None, *, settings: PacificCliSettings
    ) -> PacificCliAgentRunStore:
        """Where a profile's run is kept when nothing moves it: one file per profile
        under the configuration directory. None is PACIFIC_BASE_URL standing in for a profile."""
        stem = name or PACIFIC_CLI_AGENT_RUN_ENVIRONMENT_FILE_STEM
        return cls(
            settings.resolved_config_dir()
            / PACIFIC_CLI_AGENT_RUN_DIR_NAME
            / f"{stem}{PACIFIC_CLI_AGENT_RUN_FILE_SUFFIX}",
            lock_timeout=settings.credentials_lock_timeout,
        )

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> PacificCliAgentRunSavedRun | None:
        """The saved run, or None when there is none. Raises ``PacificCliError`` for a file that is not one.

        The error names the file and what is wrong with it, never what it holds.
        """
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return PacificCliAgentRunSavedRun.model_validate_json(text)
        except ValidationError as exc:
            # Pydantic's own message repeats the input, which here is a private key.
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'the file'}: "
                f"{error['msg']}"
                for error in exc.errors(include_input=False, include_url=False)
            )
            raise PacificCliError(
                f"{self._path} is not a saved agent run ({problems}). Delete it "
                "with `pacific agent-run end` and start again."
            ) from None

    @contextmanager
    def locked(self) -> Generator[None]:
        """Hold the run file against every other pacific command until the block ends.

        Renewing reads the run to decide a write, so it happens inside this:
        a second command sees the first one's token instead of asking for
        another.
        """
        self._make_directory()
        try:
            self._lock.acquire()
        except Timeout as exc:
            raise PacificCliError(
                f"Another pacific command has held {self._lock.lock_file} for "
                f"{self._lock_timeout}; let it finish and run this again"
            ) from exc
        try:
            yield
        finally:
            self._lock.release()

    def save(self, run: PacificCliAgentRunSavedRun) -> None:
        """Replace the run file atomically, created owner-only so the key is never briefly readable by others.

        The key is first written to a new file of an unguessable name, which
        must not exist: ``--run-file`` can point into a directory others write
        to, and a file or link somebody left ready there is never written into.
        """
        with self.locked():
            staging = self._path.with_name(
                f".{self._path.name}."
                f"{secrets.token_hex(PACIFIC_CLI_AGENT_RUN_STAGING_NAME_BYTES)}"
                f"{PACIFIC_CLI_AGENT_RUN_STAGING_SUFFIX}"
            )
            descriptor = os.open(
                staging,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                PACIFIC_CLI_AGENT_RUN_FILE_MODE,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(run.model_dump_json(indent=2))
                    handle.write("\n")
                os.replace(staging, self._path)
            finally:
                # Gone already once it is in place; a write that failed leaves no key behind.
                staging.unlink(missing_ok=True)

    def delete(self) -> bool:
        """Delete the run file, key included. Returns whether there was one."""
        if not self._path.parent.is_dir():
            return False
        with self.locked():
            existed = self._path.exists()
            self._path.unlink(missing_ok=True)
        # The lock is this file's alone, so it goes with it.
        Path(self._lock.lock_file).unlink(missing_ok=True)
        return existed

    def _make_directory(self) -> None:
        """Make the run file's directory, and any above it that is missing, owner-only."""
        directory = self._path.parent
        missing = [
            candidate
            for candidate in (directory, *directory.parents)
            if not candidate.exists()
        ]
        for candidate in reversed(missing):
            candidate.mkdir(mode=PACIFIC_CLI_AGENT_RUN_DIR_MODE, exist_ok=True)
