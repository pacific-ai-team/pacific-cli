"""The Pacific CLI's profiles: which servers a person talks to, and as whom.

Two files under the configuration directory. ``config.json`` names each profile's
server and the current profile; ``credentials.json`` holds each profile's API key
or browser session and is owner-only. Splitting them keeps the file a person
edits or shares free of secrets, as the AWS and GitHub CLIs do.

Beside the stored profiles there is always ``prod``, Pacific's cloud, which a
command runs as when nothing else chooses a profile. It lives in code, not in
``config.json``, so a new install signs in without adding one; a stored profile
named ``prod`` replaces it.
"""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import BaseModel, ValidationError

from pacific_cli.auth.config import (
    PACIFIC_CLI_BUILT_IN_PROFILES,
    PACIFIC_CLI_CONFIG_DIR_MODE,
    PACIFIC_CLI_CONFIG_FILE_MODE,
    PACIFIC_CLI_CONFIG_FILE_NAME,
    PACIFIC_CLI_CREDENTIALS_FILE_MODE,
    PACIFIC_CLI_CREDENTIALS_FILE_NAME,
    PACIFIC_CLI_CREDENTIALS_LOCK_FILE_NAME,
    PACIFIC_CLI_DEFAULT_PROFILE_NAME,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliConfig,
    PacificCliCredential,
    PacificCliCredentials,
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProfile,
    PacificCliProfileForgetter,
    PacificCliProfileName,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
    PacificCliSessionSlot,
)
from pacific_cli.files import PacificCliFileService


class PacificCliProfileService:
    """Reads and writes profiles and credentials, and picks the one a command runs as."""

    def __init__(
        self,
        settings: PacificCliSettings,
        *,
        environment: PacificCliEnvironment,
        forgetters: Sequence[PacificCliProfileForgetter] = (),
    ) -> None:
        """``forgetters`` are the other areas that keep something under a
        profile's name (an agent run, for one). Each is called with the name
        when the profile is removed or pointed at another server, which are
        the two times what it kept stops being the profile's."""
        self._directory = settings.resolved_config_dir()
        self._environment = environment
        self._forgetters = tuple(forgetters)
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

    def profiles(self) -> dict[PacificCliProfileName, PacificCliProfile]:
        """Every profile a command can run as: the stored ones, over the built-ins."""
        return {**PACIFIC_CLI_BUILT_IN_PROFILES.root, **self.config().profiles}

    def current(self) -> PacificCliProfileName:
        """The profile used when none is named: the stored choice, else the built-in default."""
        return self.config().current_profile or PACIFIC_CLI_DEFAULT_PROFILE_NAME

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
        mcp_url: str | None = None,
        egress_url: str | None = None,
        make_current: bool,
    ) -> PacificCliProfile:
        """Create or repoint a profile. Repointing signs it out and forgets what
        was kept for it: its credential, and its agent run, were for the old server.

        Re-adding a profile with the same server keeps its sign-in, so this is
        also how an MCP endpoint or an agent egress is added to an existing
        profile; leaving ``mcp_url`` or ``egress_url`` out keeps the one it had.
        An egress is one server's, so it is kept only while the server stays.
        """
        config = self.config()
        previous = self.profiles().get(name)
        profile = PacificCliProfile(
            base_url=base_url, mcp_url=mcp_url, egress_url=egress_url
        )
        same_server = previous is not None and previous.base_url == profile.base_url
        if previous is not None:
            kept: dict[str, str | None] = {}
            # A built-in's MCP endpoint belongs to its server, so it carries
            # over only while the replacement keeps that server.
            if mcp_url is None and (name in config.profiles or same_server):
                kept["mcp_url"] = previous.mcp_url
            if egress_url is None and same_server:
                kept["egress_url"] = previous.egress_url
            profile = profile.model_copy(update=kept)
        if previous is not None and not same_server:
            self.clear_credential(name)
            self._forget(name)
        if previous is not None and previous.mcp_url != profile.mcp_url:
            self.clear_session(name, slot=PacificCliSessionSlot.MCP)
        current = name if make_current else config.current_profile
        self._write_config(
            PacificCliConfig(
                current_profile=current, profiles={**config.profiles, name: profile}
            )
        )
        return profile

    def require_stored(self, name: PacificCliProfileName) -> None:
        """Raise unless ``name`` is a stored profile, before anything is signed out or removed."""
        if name in self.config().profiles:
            return
        if name in PACIFIC_CLI_BUILT_IN_PROFILES.root:
            raise PacificCliError(
                f"{name} is built in and cannot be removed; use "
                f"`pacific -p {name} logout` to sign out of it"
            )
        raise PacificCliError(f"No profile named {name!r}")

    def remove(self, name: PacificCliProfileName) -> None:
        self.require_stored(name)
        config = self.config()
        self.clear_credential(name)
        self.clear_session(name, slot=PacificCliSessionSlot.MCP)
        self._forget(name)
        remaining = {
            key: value for key, value in config.profiles.items() if key != name
        }
        current = None if config.current_profile == name else config.current_profile
        self._write_config(
            PacificCliConfig(current_profile=current, profiles=remaining)
        )

    def use(self, name: PacificCliProfileName) -> None:
        if name not in self.profiles():
            raise PacificCliError(
                f"No profile named {name!r}; add it with `pacific profile add {name} --base-url URL`"
            )
        self._write_config(self.config().model_copy(update={"current_profile": name}))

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
                stored.model_copy(
                    update={"profiles": {**stored.profiles, name: credential}}
                )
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
                stored.model_copy(
                    update={
                        "profiles": {
                            key: value
                            for key, value in stored.profiles.items()
                            if key != name
                        }
                    }
                )
            )
            return credential

    def session(
        self, name: PacificCliProfileName, *, slot: PacificCliSessionSlot
    ) -> PacificCliOAuthCredential | None:
        """A profile's browser session for ``slot``, as stored now."""
        stored = self.credentials()
        match slot:
            case PacificCliSessionSlot.API:
                credential = stored.profiles.get(name)
                return (
                    credential
                    if isinstance(credential, PacificCliOAuthCredential)
                    else None
                )
            case PacificCliSessionSlot.MCP:
                return stored.mcp_sessions.get(name)

    def save_session(
        self,
        name: PacificCliProfileName,
        *,
        slot: PacificCliSessionSlot,
        session: PacificCliOAuthCredential,
    ) -> None:
        match slot:
            case PacificCliSessionSlot.API:
                self.save_credential(name, credential=session)
            case PacificCliSessionSlot.MCP:
                with self.credentials_locked():
                    stored = self.credentials()
                    self._write_credentials(
                        stored.model_copy(
                            update={
                                "mcp_sessions": {**stored.mcp_sessions, name: session}
                            }
                        )
                    )

    def clear_session(
        self, name: PacificCliProfileName, *, slot: PacificCliSessionSlot
    ) -> PacificCliOAuthCredential | None:
        """Forget a profile's session for ``slot``; returns it so a caller can revoke it."""
        match slot:
            case PacificCliSessionSlot.API:
                cleared = self.clear_credential(name)
                return (
                    cleared if isinstance(cleared, PacificCliOAuthCredential) else None
                )
            case PacificCliSessionSlot.MCP:
                with self.credentials_locked():
                    stored = self.credentials()
                    session = stored.mcp_sessions.get(name)
                    if session is None:
                        return None
                    self._write_credentials(
                        stored.model_copy(
                            update={
                                "mcp_sessions": {
                                    key: value
                                    for key, value in stored.mcp_sessions.items()
                                    if key != name
                                }
                            }
                        )
                    )
                    return session

    def resolve(
        self, requested: PacificCliProfileName | None
    ) -> PacificCliResolvedProfile:
        """The profile a command runs as: ``--profile``, then ``PACIFIC_PROFILE``, then the current one.

        With none of those, ``PACIFIC_BASE_URL`` (and ``PACIFIC_API_KEY``) stand
        in for a profile, which is how a CI job runs without a config file; and
        without that, the built-in ``prod`` profile.
        ``PACIFIC_API_KEY`` replaces whichever profile's credential is chosen.
        """
        environment = self._environment
        config = self.config()
        env_credential = (
            PacificCliApiKeyCredential(api_key=environment.api_key)
            if environment.api_key is not None
            else None
        )
        if requested is not None:
            source, name = PacificCliProfileSource.FLAG, requested
        elif environment.profile is not None:
            source, name = PacificCliProfileSource.ENVIRONMENT, environment.profile
        elif config.current_profile is not None:
            source, name = PacificCliProfileSource.CURRENT, config.current_profile
        elif environment.base_url is not None:
            return PacificCliResolvedProfile(
                name=None,
                source=PacificCliProfileSource.ENVIRONMENT_ONLY,
                base_url=environment.base_url,
                credential=env_credential,
                credential_from_environment=env_credential is not None,
                mcp_url=environment.mcp_url,
                egress_url=environment.egress_url,
                egress_from_environment=environment.egress_url is not None,
            )
        else:
            source, name = (
                PacificCliProfileSource.DEFAULT,
                PACIFIC_CLI_DEFAULT_PROFILE_NAME,
            )
        profile = self.profiles().get(name)
        if profile is None:
            raise PacificCliError(
                f"No profile named {name!r} (chosen by {source.value}); "
                f"add it with `pacific profile add {name} --base-url URL`"
            )
        stored = self.credentials()
        return PacificCliResolvedProfile(
            name=name,
            source=source,
            base_url=profile.base_url,
            credential=(
                env_credential
                if env_credential is not None
                else stored.profiles.get(name)
            ),
            credential_from_environment=env_credential is not None,
            mcp_url=profile.mcp_url or environment.mcp_url,
            mcp_session=stored.mcp_sessions.get(name),
            egress_url=environment.egress_url or profile.egress_url,
            egress_from_environment=environment.egress_url is not None,
        )

    def _forget(self, name: PacificCliProfileName) -> None:
        """Have every other area drop what it keeps under this profile's name."""
        for forget in self._forgetters:
            forget(name)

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
        PacificCliFileService.replace(
            path, text=f"{model.model_dump_json(indent=2)}\n", mode=mode
        )
