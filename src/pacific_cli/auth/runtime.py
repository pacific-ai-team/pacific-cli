"""What every ``pacific`` command shares: settings, the profile store, one HTTP client."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProfileForgetter,
    PacificCliProfileName,
    PacificCliResolvedProfile,
    PacificCliSessionSlot,
    PacificCliStoredProfile,
)
from pacific_cli.config import PACIFIC_CLI_VERSION
from pacific_cli.mcp.client import PacificCliMcpClient


class PacificCliRuntime:
    """Built once per command by the root group and handed to each command as ``ctx.obj``."""

    def __init__(
        self,
        settings: PacificCliSettings,
        *,
        environment: PacificCliEnvironment,
        http: httpx.Client,
        requested_profile: PacificCliProfileName | None,
        profile_forgetters: Sequence[PacificCliProfileForgetter] = (),
    ) -> None:
        """``profile_forgetters`` come from the areas that keep something under a
        profile's name; the root command registers them, so this package
        imports none of those areas."""
        self.settings = settings
        self.http = http
        self.profiles = PacificCliProfileService(
            settings, environment=environment, forgetters=profile_forgetters
        )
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
            egress_url=profile.egress_url,
        )

    def client(self) -> PacificCliApiClient:
        return PacificCliApiClient(
            self.resolved(),
            http=self.http,
            profiles=self.profiles,
            oauth=self.oauth,
            settings=self.settings,
        )

    def mcp_client(self) -> PacificCliMcpClient:
        """The profile's MCP endpoint, called as its MCP sign-in."""
        profile = self.resolved()
        label = profile.name or "PACIFIC_BASE_URL"
        if profile.mcp_url is None:
            raise PacificCliError(
                f"{label} names no MCP endpoint; add one with `pacific profile add "
                f"{profile.name or 'NAME'} --base-url {profile.base_url} --mcp-url URL` "
                "(https://mcp.pacific.app for Pacific's cloud)"
            )
        if profile.name is None or profile.mcp_session is None:
            raise PacificCliError(
                f"{label} is not signed in to {profile.mcp_url}; run "
                "`pacific login --mcp`"
            )
        return PacificCliMcpClient(
            profile.mcp_url,
            profile_name=profile.name,
            session=profile.mcp_session,
            http=self.http,
            profiles=self.profiles,
            oauth=self.oauth,
            settings=self.settings,
            client_version=PACIFIC_CLI_VERSION,
        )

    def sign_out_mcp(self, name: PacificCliProfileName) -> str | None:
        """Forget a profile's MCP sign-in, revoking it first; None when it had none."""
        stored = self.profiles.session(name, slot=PacificCliSessionSlot.MCP)
        if stored is None:
            return None
        try:
            revoked = self.oauth.revoke(stored)
        except (PacificCliError, httpx.TransportError) as exc:
            self.profiles.clear_session(name, slot=PacificCliSessionSlot.MCP)
            return f"Signed out of MCP locally, but the server did not confirm revoking it: {exc}"
        self.profiles.clear_session(name, slot=PacificCliSessionSlot.MCP)
        if not revoked:
            return "Signed out of MCP locally; it lasts until it expires."
        return "Signed out of MCP and revoked it."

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
