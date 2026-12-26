"""The public API, called as one profile."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from http import HTTPMethod

import httpx
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.sessions import PacificCliSessionRenewer
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliCredential,
    PacificCliError,
    PacificCliErrorBody,
    PacificCliOAuthCredential,
    PacificCliProfileSource,
    PacificCliReply,
    PacificCliResolvedProfile,
    PacificCliSessionSlot,
    PacificCliUploadPart,
)

#: A query string's values, as httpx encodes them (a bool becomes ``true``/``false``).
type PacificCliQueryParams = Mapping[str, str | int | bool]

_JSON = TypeAdapter(JsonValue)


class PacificCliApiClient:
    """Sends requests to a Pacific server as one profile, renewing a browser session as it goes.

    A session about to expire is refreshed before the request, and a 401 is
    refreshed and retried once. Either way the rotated session is written back
    to the profile, because the refresh token it replaced is dead.
    """

    def __init__(
        self,
        profile: PacificCliResolvedProfile,
        *,
        http: httpx.Client,
        profiles: PacificCliProfileService,
        oauth: PacificCliOAuthService,
        settings: PacificCliSettings,
    ) -> None:
        self._profile = profile
        self._credential: PacificCliCredential | None = profile.credential
        self._http = http
        self._profiles = profiles
        self._oauth = oauth
        self._settings = settings
        self._renewer = PacificCliSessionRenewer(
            profiles=profiles, oauth=oauth, settings=settings
        )

    @property
    def profile(self) -> PacificCliResolvedProfile:
        return self._profile

    def bearer(self) -> str:
        """The token to send now, refreshed first if it is about to expire."""
        match self._credential:
            case None:
                profile = self._profile.name or "PACIFIC_BASE_URL"
                raise PacificCliError(
                    f"{profile} is signed out; run `pacific login` or `pacific auth set-key`"
                )
            case PacificCliApiKeyCredential(api_key=api_key):
                key = api_key.get_secret_value()
                if not key or any(character.isspace() for character in key):
                    # Sent, it fails in the HTTP library, whose error quotes the
                    # header -- the stored value -- back to the terminal.
                    where = (
                        "PACIFIC_API_KEY"
                        if self._profile.credential_from_environment
                        else f"the key stored on {self._profile.name or 'this profile'}"
                    )
                    raise PacificCliError(
                        f"{where} is not one API key (it is empty or has spaces or "
                        "line breaks), so it was not sent. Replace it: `pacific "
                        f"-p {self._profile.name or 'NAME'} auth set-key`, or sign "
                        "in with `pacific login`."
                    )
                return key
            case PacificCliOAuthCredential() as session:
                if session.expires_within(
                    self._settings.token_refresh_window, now=datetime.now(UTC)
                ):
                    session = self._refresh(session)
                return session.access_token.get_secret_value()

    def request(
        self,
        method: HTTPMethod,
        *,
        path: str,
        params: PacificCliQueryParams | None = None,
        json_body: JsonValue | None = None,
        form: Mapping[str, str] | None = None,
        files: Sequence[PacificCliUploadPart] = (),
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Send one request; a refusal raises :class:`PacificCliApiError` with the server's reason.

        ``headers`` go with it beside the credential, which they cannot replace.
        """
        response = self._send(
            method,
            path=path,
            params=params,
            json_body=json_body,
            form=form,
            files=files,
            headers=headers,
        )
        # Retried once with a fresh token. An upload is retried too: each attempt
        # opens its files anew (see _send).
        # A one-off session (no profile name) is never refreshed: it lives for
        # one command, and a rotated token would have nowhere to be kept.
        if (
            response.status_code == httpx.codes.UNAUTHORIZED
            and isinstance(self._credential, PacificCliOAuthCredential)
            and self._profile.source is not PacificCliProfileSource.ONE_OFF_SIGN_IN
        ):
            self._refresh(self._credential)
            response = self._send(
                method,
                path=path,
                params=params,
                json_body=json_body,
                form=form,
                files=files,
                headers=headers,
            )
        if response.is_error:
            raise PacificCliApiError(
                self._refusal(response),
                status_code=response.status_code,
                body=response.content,
            )
        return response

    def parsed[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        json_body: JsonValue | None = None,
    ) -> ModelT:
        """Send a request and read its answer as ``model``."""
        response = self.request(method, path=path, params=params, json_body=json_body)
        return model.model_validate_json(response.content)

    def replied[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        json_body: JsonValue | None = None,
    ) -> PacificCliReply[ModelT]:
        """Send a request and read its answer as ``model``, keeping the body as served for ``--json``."""
        response = self.request(method, path=path, params=params, json_body=json_body)
        return PacificCliReply[ModelT](
            parsed=model.model_validate_json(response.content),
            raw=_JSON.validate_json(response.content),
        )

    def _send(
        self,
        method: HTTPMethod,
        *,
        path: str,
        params: PacificCliQueryParams | None,
        json_body: JsonValue | None,
        form: Mapping[str, str] | None,
        files: Sequence[PacificCliUploadPart],
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        bearer = self.bearer()
        # Opened for this attempt only: httpx streams each file as it sends, so
        # nothing holds a whole document in memory, and a second attempt reads
        # from the start rather than from wherever the first one stopped.
        with ExitStack() as handles:
            return self._http.request(
                method,
                f"{self._profile.base_url}{path}",
                params=params,
                json=json_body,
                data=form,
                files=[
                    (
                        part.field,
                        (part.path.name, handles.enter_context(part.path.open("rb"))),
                    )
                    for part in files
                ]
                or None,
                # The credential last: nothing a caller passes stands in for it.
                headers={**(headers or {}), "Authorization": f"Bearer {bearer}"},
            )

    def _refresh(self, session: PacificCliOAuthCredential) -> PacificCliOAuthCredential:
        """The profile's session renewed, by this command or by one that got there first."""
        name = self._profile.name
        if name is None:
            # Only a stored profile holds a browser session; PACIFIC_API_KEY is a key.
            raise ValueError("a browser session must belong to a named profile")
        renewed = self._renewer.renew(
            session, name=name, slot=PacificCliSessionSlot.API
        )
        self._credential = renewed
        return renewed

    @staticmethod
    def _refusal(response: httpx.Response) -> str:
        """The server's reason, as one line: its code and message, or FastAPI's detail.

        It names the request, because one command can send several. A page from
        a proxy in front of the server (a Cloudflare timeout) is HTML; only its
        title is shown, not the page.
        """
        reason = response.reason_phrase.strip("<> ")
        reason = "" if reason in ("", "none") else f" {reason}"
        request = response.request
        prefix = (
            f"{response.status_code}{reason} from {request.method} {request.url.path}"
        )
        try:
            body = PacificCliErrorBody.model_validate_json(response.content)
        except ValidationError:
            if response.headers.get("content-type", "").startswith("text/html"):
                title = re.search(
                    r"<title[^>]*>(.*?)</title>",
                    response.text,
                    re.IGNORECASE | re.DOTALL,
                )
                text = (
                    " ".join(title.group(1).split()) if title else "an HTML error page"
                )
            else:
                text = response.text.strip()[:1000]
            return f"{prefix}: {text}" if text else prefix
        parts = [part for part in (body.error, body.message) if part]
        if isinstance(body.detail, str):
            parts.append(body.detail)
        elif body.detail is not None:
            parts.append(json.dumps(body.detail))
        return f"{prefix}: {' - '.join(parts)}" if parts else prefix
