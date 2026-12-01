"""API keys over the public API, from a browser sign-in that asked for ``keys:manage``.

The server lets nothing else manage keys: never an API key, and never a session
that did not ask, or one approved too long ago to create a key. So each command
first tries the profile's own browser session, if it has one; when the server
refuses it for one of those reasons, it signs in once in the browser asking for
``keys:manage`` alone (the member's full access), sends the request again with
that session, and revokes the session as soon as the command is done.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from http import HTTPMethod
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliBrowserOpener,
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
    PacificCliSessionEndedError,
)
from pacific_cli.keys.config import (
    PACIFIC_CLI_KEY_MANAGEMENT_SCOPE,
    PACIFIC_CLI_KEYS_PATH,
)
from pacific_cli.keys.types import (
    PacificCliApiKeyList,
    PacificCliApiKeyRequest,
    PacificCliCreatedApiKey,
    PacificCliKeyId,
    PacificCliKeyLifetime,
    PacificCliKeyRefusalBody,
    PacificCliKeyRefusalResponse,
    PacificCliRevoked,
)


class PacificCliKeyService:
    """Your own API keys, managed from a browser sign-in."""

    def __init__(
        self,
        runtime: PacificCliRuntime,
        *,
        open_browser: PacificCliBrowserOpener,
        notify: Callable[[str], None],
    ) -> None:
        self._runtime = runtime
        self._open_browser = open_browser
        self._notify = notify

    def list_keys(self) -> PacificCliApiKeyList:
        return self._as_manager(
            lambda client: client.parsed(
                PacificCliApiKeyList, method=HTTPMethod.GET, path=PACIFIC_CLI_KEYS_PATH
            )
        )

    def create_key(
        self,
        *,
        scopes: Sequence[str],
        name: str | None,
        lifetime: PacificCliKeyLifetime,
    ) -> PacificCliCreatedApiKey:
        request = PacificCliApiKeyRequest(
            scopes=list(scopes), name=name, expires_in=lifetime
        )
        return self._as_manager(
            lambda client: PacificCliCreatedApiKey.model_validate_json(
                client.request(
                    HTTPMethod.POST,
                    path=PACIFIC_CLI_KEYS_PATH,
                    json_body=request.model_dump(mode="json", exclude_none=True),
                ).content
            )
        )

    def revoke_key(self, key_id: PacificCliKeyId) -> PacificCliRevoked:
        return self._as_manager(
            lambda client: client.parsed(
                PacificCliRevoked,
                method=HTTPMethod.DELETE,
                path=f"{PACIFIC_CLI_KEYS_PATH}/{quote(key_id, safe='')}",
            )
        )

    def _as_manager[ResultT](
        self, send: Callable[[PacificCliApiClient], ResultT]
    ) -> ResultT:
        """``send`` with the profile's own session, or a one-off sign-in when that is refused."""
        profile = self._runtime.resolved()
        if isinstance(profile.credential, PacificCliOAuthCredential):
            try:
                return send(self._runtime.client())
            except PacificCliSessionEndedError as exc:
                # The stored session could not be renewed: the same fix as a
                # profile with no session at all, so the same fallback.
                self._notify(
                    f"{exc.message}\nSigning in once for this command, asking to "
                    "manage keys; the sign-in is revoked when it is done."
                )
            except PacificCliApiError as exc:
                refusal = self._key_refusal(exc)
                if refusal is None:
                    raise
                self._notify(
                    f"{refusal.message}\nSigning in once more, asking to manage "
                    "keys; this sign-in is revoked when the command is done."
                )
        else:
            self._notify(
                "API keys are managed from a browser sign-in, never with a key. "
                "Signing in for this command; the sign-in is revoked when it is done."
            )
        return self._with_one_off_sign_in(profile, send=send)

    def _with_one_off_sign_in[ResultT](
        self,
        profile: PacificCliResolvedProfile,
        *,
        send: Callable[[PacificCliApiClient], ResultT],
    ) -> ResultT:
        runtime = self._runtime
        signed_in = runtime.oauth.login(
            profile.base_url,
            scopes=(PACIFIC_CLI_KEY_MANAGEMENT_SCOPE,),
            open_browser=self._open_browser,
        )
        client = PacificCliApiClient(
            PacificCliResolvedProfile(
                name=None,
                source=PacificCliProfileSource.ONE_OFF_SIGN_IN,
                base_url=profile.base_url,
                credential=signed_in.credential,
                credential_from_environment=False,
            ),
            http=runtime.http,
            profiles=runtime.profiles,
            oauth=runtime.oauth,
            settings=runtime.settings,
        )
        try:
            return send(client)
        finally:
            try:
                runtime.oauth.revoke(signed_in.credential)
            except (PacificCliError, httpx.TransportError) as exc:
                # Never masks what send raised or returned: the key was already
                # created or refused, and saying so is the command's answer.
                self._notify(
                    f"The one-off sign-in could not be revoked ({exc}); it ends on "
                    "its own within the hour."
                )

    @staticmethod
    def _key_refusal(exc: PacificCliApiError) -> PacificCliKeyRefusalBody | None:
        """Why the server refused the caller as a key manager; None for any other error."""
        try:
            return PacificCliKeyRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            return None
