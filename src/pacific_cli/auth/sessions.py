"""Renewing a profile's browser session, whichever resource it is for."""

from __future__ import annotations

from datetime import UTC, datetime

from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliOAuthCredential,
    PacificCliProfileName,
    PacificCliSessionEndedError,
    PacificCliSessionSlot,
)


class PacificCliSessionRenewer:
    """Renews one profile's session in one slot, never twice at once across pacific commands."""

    def __init__(
        self,
        *,
        profiles: PacificCliProfileService,
        oauth: PacificCliOAuthService,
        settings: PacificCliSettings,
    ) -> None:
        self._profiles = profiles
        self._oauth = oauth
        self._settings = settings

    def fresh(
        self,
        session: PacificCliOAuthCredential,
        *,
        name: PacificCliProfileName,
        slot: PacificCliSessionSlot,
    ) -> PacificCliOAuthCredential:
        """``session``, renewed first if its access token is about to expire."""
        if session.expires_within(
            self._settings.token_refresh_window, now=datetime.now(UTC)
        ):
            return self.renew(session, name=name, slot=slot)
        return session

    def renew(
        self,
        session: PacificCliOAuthCredential,
        *,
        name: PacificCliProfileName,
        slot: PacificCliSessionSlot,
    ) -> PacificCliOAuthCredential:
        """The session renewed, by this command or by one that got there first.

        The refresh token rotates and the broker revokes the whole session when a
        spent one is presented again, so two commands must never renew the same
        session. The stored copy is reread under the credentials lock: when
        another command has already rotated it, that rotation is used as it is
        (or renewed in turn if it too is about to expire).
        """
        with self._profiles.credentials_locked():
            stored = self._profiles.session(name, slot=slot)
            if stored is None:
                raise PacificCliSessionEndedError(self._signed_out(name, slot=slot))
            if (
                stored.refresh_token.get_secret_value()
                != session.refresh_token.get_secret_value()
            ):
                if not stored.expires_within(
                    self._settings.token_refresh_window, now=datetime.now(UTC)
                ):
                    return stored
                session = stored
            renewed = self._oauth.refresh(session)
            self._profiles.save_session(name, slot=slot, session=renewed)
            return renewed

    @staticmethod
    def _signed_out(name: PacificCliProfileName, *, slot: PacificCliSessionSlot) -> str:
        match slot:
            case PacificCliSessionSlot.API:
                return (
                    f"{name} was signed out or given an API key while this command "
                    "ran; run it again"
                )
            case PacificCliSessionSlot.MCP:
                return (
                    f"{name} was signed out of its MCP endpoint while this command "
                    "ran; run `pacific auth login --mcp` and try again"
                )
