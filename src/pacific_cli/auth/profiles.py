"""The Pacific CLI's profiles: which servers a person talks to, and as whom.

Two files under the configuration directory. ``config.json`` names each profile's
server and the current profile; ``credentials.json`` holds each profile's API key
or browser session and is owner-only. Splitting them keeps the file a person
edits or shares free of secrets, as the AWS and GitHub CLIs do.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import BaseModel, ValidationError

from pacific_cli.auth.config import (
    PACIFIC_CLI_CONFIG_DIR_MODE,
    PACIFIC_CLI_CONFIG_FILE_MODE,
    PACIFIC_CLI_CONFIG_FILE_NAME,
    PACIFIC_CLI_CREDENTIALS_FILE_MODE,
    PACIFIC_CLI_CREDENTIALS_FILE_NAME,
    PACIFIC_CLI_CREDENTIALS_LOCK_FILE_NAME,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliConfig,
    PacificCliCredential,
    PacificCliCredentials,
    PacificCliError,
    PacificCliProfile,
    PacificCliProfileName,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)


class PacificCliProfileService:
    """Reads and writes profiles and credentials, and picks the one a command runs as."""

    def __init__(
        self, settings: PacificCliSettings, *, environment: PacificCliEnvironment
    ) -> None:
        self._directory = settings.resolved_config_dir()
        self._environment = environment
        self._lock_timeout = settings.credentials_lock_timeout
        # One lock object per service, so a save inside a held block re-enters
        # it rather than waiting on itself.
        self._credentials_lock = FileLock(
            self._directory / PACIFIC_CLI_CREDENTIALS_LOCK_FILE_NAME,
            timeout=settings.credentials_lock_timeout.total_seconds(),
        )

    @property
    def directory(self) -> Path:
        return self._directory

    def config(self) -> PacificCliConfig:
        return (
            self._read(
                self._directory / PACIFIC_CLI_CONFIG_FILE_NAME, model=PacificCliConfig
            )
            or PacificCliConfig()
        )

    def credentials(self) -> PacificCliCredentials:
        return (
            self._read(
                self._directory / PACIFIC_CLI_CREDENTIALS_FILE_NAME,
                model=PacificCliCredentials,
            )
            or PacificCliCredentials()
        )

    def add(
        self,
        name: PacificCliProfileName,
        *,
        base_url: str,
        make_current: bool,
    ) -> PacificCliProfile:
        """Create or repoint a profile. Repointing signs it out: its credential was for the old server."""
        config = self.config()
        profile = PacificCliProfile(base_url=base_url)
        previous = config.profiles.get(name)
        if previous is not None and previous.base_url != profile.base_url:
            self.clear_credential(name)
        current = (
            name
            if make_current or config.current_profile is None
            else config.current_profile
        )
        self._write_config(
            PacificCliConfig(
                current_profile=current, profiles={**config.profiles, name: profile}
            )
        )
        return profile

    def remove(self, name: PacificCliProfileName) -> None:
        config = self.config()
        if name not in config.profiles:
            raise PacificCliError(f"No profile named {name!r}")
        self.clear_credential(name)
        remaining = {
            key: value for key, value in config.profiles.items() if key != name
        }
        current = None if config.current_profile == name else config.current_profile
        self._write_config(
            PacificCliConfig(current_profile=current, profiles=remaining)
        )

    def use(self, name: PacificCliProfileName) -> None:
        config = self.config()
        if name not in config.profiles:
            raise PacificCliError(
                f"No profile named {name!r}; add it with `pacific profile add {name} --base-url URL`"
            )
        self._write_config(config.model_copy(update={"current_profile": name}))

    @contextmanager
    def credentials_locked(self) -> Generator[None]:
        """Hold the credentials against every other pacific command until the block ends.

        A read that decides a write (renewing a session, replacing one profile's
        credential among several) happens inside it, so a second command sees
        the first one's result instead of overwriting it or spending the same
        refresh token.
        """
        self._directory.mkdir(
            mode=PACIFIC_CLI_CONFIG_DIR_MODE, parents=True, exist_ok=True
        )
        try:
            self._credentials_lock.acquire()
        except Timeout as exc:
            raise PacificCliError(
                f"Another pacific command has held {self._credentials_lock.lock_file} "
                f"for {self._lock_timeout}; let it finish and run this again"
            ) from exc
        try:
            yield
        finally:
            self._credentials_lock.release()

    def save_credential(
        self, name: PacificCliProfileName, *, credential: PacificCliCredential
    ) -> None:
        with self.credentials_locked():
            stored = self.credentials()
            self._write_credentials(
                PacificCliCredentials(profiles={**stored.profiles, name: credential})
            )

    def clear_credential(
        self, name: PacificCliProfileName
    ) -> PacificCliCredential | None:
        """Forget a profile's credential; returns what was stored so a caller can revoke it."""
        with self.credentials_locked():
            stored = self.credentials()
            credential = stored.profiles.get(name)
            if credential is None:
                return None
            self._write_credentials(
                PacificCliCredentials(
                    profiles={
                        key: value
                        for key, value in stored.profiles.items()
                        if key != name
                    }
                )
            )
            return credential

    def resolve(
        self, requested: PacificCliProfileName | None
    ) -> PacificCliResolvedProfile:
        """The profile a command runs as: ``--profile``, then ``PACIFIC_PROFILE``, then the current one.

        With none of those, ``PACIFIC_BASE_URL`` (and ``PACIFIC_API_KEY``) stand
        in for a profile, which is how a CI job runs without a config file.
        ``PACIFIC_API_KEY`` replaces whichever profile's credential is chosen.
        """
        environment = self._environment
        config = self.config()
        if requested is not None:
            source, name = PacificCliProfileSource.FLAG, requested
        elif environment.profile is not None:
            source, name = PacificCliProfileSource.ENVIRONMENT, environment.profile
        else:
            source, name = PacificCliProfileSource.CURRENT, config.current_profile
        env_credential = (
            PacificCliApiKeyCredential(api_key=environment.api_key)
            if environment.api_key is not None
            else None
        )
        if name is None:
            if environment.base_url is None:
                raise PacificCliError(
                    "No profile selected. Add one with "
                    "`pacific profile add NAME --base-url URL`, or set "
                    "PACIFIC_BASE_URL and PACIFIC_API_KEY."
                )
            return PacificCliResolvedProfile(
                name=None,
                source=PacificCliProfileSource.ENVIRONMENT_ONLY,
                base_url=environment.base_url,
                credential=env_credential,
                credential_from_environment=env_credential is not None,
            )
        profile = config.profiles.get(name)
        if profile is None:
            raise PacificCliError(
                f"No profile named {name!r} (chosen by {source.value}); "
                f"add it with `pacific profile add {name} --base-url URL`"
            )
        return PacificCliResolvedProfile(
            name=name,
            source=source,
            base_url=profile.base_url,
            credential=(
                env_credential
                if env_credential is not None
                else self.credentials().profiles.get(name)
            ),
            credential_from_environment=env_credential is not None,
        )

    def _write_config(self, config: PacificCliConfig) -> None:
        self._write(
            self._directory / PACIFIC_CLI_CONFIG_FILE_NAME,
            model=config,
            mode=PACIFIC_CLI_CONFIG_FILE_MODE,
        )

    def _write_credentials(self, credentials: PacificCliCredentials) -> None:
        self._write(
            self._directory / PACIFIC_CLI_CREDENTIALS_FILE_NAME,
            model=credentials,
            mode=PACIFIC_CLI_CREDENTIALS_FILE_MODE,
        )

    @staticmethod
    def _read[ModelT: BaseModel](path: Path, *, model: type[ModelT]) -> ModelT | None:
        if not path.exists():
            return None
        try:
            return model.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise PacificCliError(f"{path} is not valid: {exc}") from exc

    def _write(self, path: Path, *, model: BaseModel, mode: int) -> None:
        """Replace ``path`` atomically, created with ``mode`` so a secret is never briefly world-readable."""
        self._directory.mkdir(
            mode=PACIFIC_CLI_CONFIG_DIR_MODE, parents=True, exist_ok=True
        )
        staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(model.model_dump_json(indent=2))
            handle.write("\n")
        os.replace(staging, path)
