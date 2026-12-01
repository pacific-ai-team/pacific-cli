"""What every ``pacific`` command shares: settings, the profile store, one HTTP client."""

from __future__ import annotations

import httpx

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProfileName,
    PacificCliResolvedProfile,
    PacificCliStoredProfile,
)


class PacificCliRuntime:
    """Built once per command by the root group and handed to each command as ``ctx.obj``."""

    def __init__(
        self,
        settings: PacificCliSettings,
        *,
        environment: PacificCliEnvironment,
        http: httpx.Client,
        requested_profile: PacificCliProfileName | None,
    ) -> None:
        self.settings = settings
        self.http = http
        self.profiles = PacificCliProfileService(settings, environment=environment)
        self.oauth = PacificCliOAuthService(http, settings=settings)
        self._requested_profile = requested_profile

    def resolved(self) -> PacificCliResolvedProfile:
        """The profile this command runs as (``--profile``, ``PACIFIC_PROFILE``, then current)."""
        return self.profiles.resolve(self._requested_profile)

    def stored_profile(self) -> PacificCliStoredProfile:
        """The selected profile, for commands that write its credential: PACIFIC_BASE_URL alone has nowhere to keep one."""
        profile = self.resolved()
        if profile.name is None:
            raise PacificCliError(
                "Signing in stores a credential on a profile; add one first with "
                "`pacific profile add NAME --base-url URL`"
            )
        return PacificCliStoredProfile(
            name=profile.name,
            base_url=profile.base_url,
            credential_from_environment=profile.credential_from_environment,
        )

    def client(self) -> PacificCliApiClient:
        return PacificCliApiClient(
            self.resolved(),
            http=self.http,
            profiles=self.profiles,
            oauth=self.oauth,
            settings=self.settings,
        )

    def sign_out(self, name: PacificCliProfileName) -> str:
        """Forget a profile's credential, revoking a browser session at the server first.

        The local credential is forgotten even when revocation fails, and the
        message says so: a session left live at the server is worth knowing about.
        """
        stored = self.profiles.credentials().profiles.get(name)
        if not isinstance(stored, PacificCliOAuthCredential):
            self.profiles.clear_credential(name)
            return "Signed out." if stored is not None else "Already signed out."
        try:
            revoked = self.oauth.revoke(stored)
        except (PacificCliError, httpx.TransportError) as exc:
            self.profiles.clear_credential(name)
            return f"Signed out locally, but the server did not confirm revoking the session: {exc}"
        self.profiles.clear_credential(name)
        if not revoked:
            return "Signed out locally; the server offers no revocation, so the session lasts until it expires."
        return "Signed out and revoked the session."
