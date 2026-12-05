"""Signing in in the browser, as an RFC 8252 native app does.

The server's own OAuth broker is the authorization server: the CLI reads its
RFC 8414 document from the server root, holds a loopback port, registers a client
for exactly that redirect (the broker matches redirects exactly, so a client
registered on an earlier port could not reuse it), and runs the authorization
code grant with PKCE. The token is bound (RFC 8707) to the public API, which is
the only resource a broker token for an OAuth app may name.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import TracebackType
from typing import Self, override
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from pydantic import SecretStr, ValidationError

from pacific_cli.auth.config import (
    PACIFIC_CLI_CALLBACK_PATH,
    PACIFIC_CLI_LOOPBACK_HOST,
    PACIFIC_CLI_OAUTH_CLIENT_NAME,
    PACIFIC_CLI_OAUTH_DISCOVERY_PATH,
    PACIFIC_CLI_OAUTH_GRANT_TYPES,
    PACIFIC_CLI_OAUTH_IDENTITY_SCOPES,
    PACIFIC_CLI_OAUTH_INVALID_GRANT,
    PACIFIC_CLI_OAUTH_RESPONSE_TYPE,
    PACIFIC_CLI_OAUTH_STATE_ENTROPY_BYTES,
    PACIFIC_CLI_OAUTH_TOKEN_ENDPOINT_AUTH_METHOD,
    PACIFIC_CLI_PKCE_METHOD,
    PACIFIC_CLI_PROTECTED_RESOURCE_PATH,
    PacificCliSettings,
)
from pacific_cli.auth.login_pages import (
    PACIFIC_CLI_LOGIN_FAILURE_PAGE,
    PACIFIC_CLI_LOGIN_SUCCESS_PAGE,
)
from pacific_cli.auth.types import (
    PacificCliBrowserOpener,
    PacificCliClientRegistration,
    PacificCliError,
    PacificCliLoopbackCallback,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliOAuthErrorBody,
    PacificCliOAuthMetadata,
    PacificCliOAuthTokens,
    PacificCliPkce,
    PacificCliProbeEnvelope,
    PacificCliProtectedResource,
    PacificCliRegisteredClient,
    PacificCliSessionEndedError,
    PacificCliSignedIn,
    PacificCliTokenResponse,
)
from pacific_cli.config import PACIFIC_CLI_PROBE_PATH, PACIFIC_CLI_PUBLIC_API_PREFIX


class PacificCliCallbackServer(HTTPServer):
    """A one-request HTTP server on loopback; keeps the first callback it receives."""

    callback: PacificCliLoopbackCallback | None = None


class PacificCliCallbackHandler(BaseHTTPRequestHandler):
    """Answers the browser's redirect, and anything else on the port with a 404."""

    def do_GET(self) -> None:  # noqa: N802 -- the name BaseHTTPRequestHandler dispatches to
        parsed = urlsplit(self.path)
        if parsed.path != PACIFIC_CLI_CALLBACK_PATH:
            self.send_error(404)
            return
        callback = PacificCliLoopbackCallback.model_validate(
            dict(parse_qsl(parsed.query))
        )
        server = self.server
        if not isinstance(server, PacificCliCallbackServer):
            raise TypeError("the callback handler serves only PacificCliCallbackServer")
        if server.callback is None:
            server.callback = callback
        page = (
            PACIFIC_CLI_LOGIN_SUCCESS_PAGE
            if callback.code is not None and callback.error is None
            else PACIFIC_CLI_LOGIN_FAILURE_PAGE
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    @override
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- the stdlib's parameter name
        """Quiet: the default writes every request to stderr, query string (the code) included."""


class PacificCliLoopbackListener:
    """A loopback port held open for the length of one sign-in."""

    def __init__(self) -> None:
        # Port 0: the kernel picks a free one, which is why the client is
        # registered only after this is bound.
        self._server = PacificCliCallbackServer(
            (PACIFIC_CLI_LOOPBACK_HOST, 0), PacificCliCallbackHandler
        )

    @property
    def redirect_uri(self) -> str:
        port = self._server.server_address[1]
        return f"http://{PACIFIC_CLI_LOOPBACK_HOST}:{port}{PACIFIC_CLI_CALLBACK_PATH}"

    def wait(self, *, timeout: timedelta) -> PacificCliLoopbackCallback:
        """Serve until the browser comes back, or ``timeout`` passes."""
        deadline = time.monotonic() + timeout.total_seconds()
        self._server.timeout = 0.5
        while self._server.callback is None:
            if time.monotonic() >= deadline:
                raise PacificCliError(
                    "Timed out waiting for the browser sign-in; run `pacific auth login` again"
                )
            self._server.handle_request()
        return self._server.callback

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._server.server_close()


class PacificCliOAuthService:
    """Browser sign-in, refresh and sign-out against a Pacific server's OAuth broker."""

    def __init__(self, http: httpx.Client, *, settings: PacificCliSettings) -> None:
        self._http = http
        self._settings = settings

    def discover(self, base_url: str) -> PacificCliOAuthMetadata:
        """The broker's RFC 8414 document, which Pacific serves at the server root."""
        url = self._well_known(base_url, path=PACIFIC_CLI_OAUTH_DISCOVERY_PATH)
        response = self._http.get(url)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise PacificCliError(
                f"{base_url} offers no browser sign-in; use an API key instead: "
                "`pacific auth set-key`"
            )
        self._raise_for_error(response, step="read the server's sign-in settings")
        try:
            metadata = PacificCliOAuthMetadata.model_validate_json(response.content)
        except ValidationError as exc:
            raise PacificCliError(
                f"{url} is not an OAuth authorization server document: {exc}"
            ) from exc
        methods = metadata.code_challenge_methods_supported
        if methods and PACIFIC_CLI_PKCE_METHOD not in methods:
            raise PacificCliError(
                f"The server's sign-in does not take PKCE {PACIFIC_CLI_PKCE_METHOD}; "
                "use an API key instead: `pacific auth set-key`"
            )
        return metadata

    def login(
        self,
        base_url: str,
        *,
        scopes: Sequence[str],
        open_browser: PacificCliBrowserOpener,
    ) -> PacificCliSignedIn:
        """Run the browser sign-in, and keep the session only if the public API takes it.

        ``scopes`` are the API scopes the session may use; none asks for the
        member's full access. The server refuses a scope it does not define, and
        the refusal comes back through the browser like any other.

        A deployment can run the broker and still not accept its tokens on the
        public API (its kill switch is off). Such a session would 401 on every
        command, so it is revoked here instead of kept.
        """
        credential = self._authorize(
            self.discover(base_url),
            resource=f"{base_url}{PACIFIC_CLI_PUBLIC_API_PREFIX}",
            scopes=scopes,
            open_browser=open_browser,
        )
        probe = self._http.get(
            f"{base_url}{PACIFIC_CLI_PROBE_PATH}",
            headers={
                "Authorization": f"Bearer {credential.access_token.get_secret_value()}"
            },
        )
        if probe.status_code == httpx.codes.UNAUTHORIZED:
            self.revoke(credential)
            raise PacificCliError(
                f"You signed in, but {base_url}'s public API does not accept browser "
                "sessions, so the session was revoked. Use an API key instead: "
                "`pacific auth set-key`"
            )
        if probe.status_code == httpx.codes.FORBIDDEN:
            # Accepted, and scoped without documents:read: the probe's scope.
            return PacificCliSignedIn(credential=credential, probe=None)
        self._raise_for_error(probe, step="check the new session with the API")
        return PacificCliSignedIn(
            credential=credential,
            probe=PacificCliProbeEnvelope.model_validate_json(probe.content).data,
        )

    def login_mcp(
        self, mcp_url: str, *, open_browser: PacificCliBrowserOpener
    ) -> PacificCliOAuthCredential:
        """Sign in to an MCP endpoint, a resource of its own, as an MCP client does.

        The endpoint names its resource and authorization server in its RFC 9728
        document; the token is bound to that resource, never to the public API.
        It asks for no API scope: what an MCP call may do is decided per tool.
        Approving the connection on the consent screen accepts the server's MCP
        terms of service, as connecting any MCP client does.
        """
        resource = self.protected_resource(mcp_url)
        if not resource.authorization_servers:
            raise PacificCliError(f"{mcp_url} names no server to sign in with")
        return self._authorize(
            self.discover(resource.authorization_servers[0]),
            resource=resource.resource,
            scopes=(),
            open_browser=open_browser,
        )

    def protected_resource(self, resource_url: str) -> PacificCliProtectedResource:
        """The RFC 9728 document of ``resource_url``, checked to name that resource."""
        url = self._well_known(resource_url, path=PACIFIC_CLI_PROTECTED_RESOURCE_PATH)
        response = self._http.get(url)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise PacificCliError(
                f"{resource_url} is not an MCP endpoint that takes a sign-in ({url} "
                "answered 404); check the profile's --mcp-url"
            )
        self._raise_for_error(response, step="read the MCP endpoint's sign-in settings")
        try:
            document = PacificCliProtectedResource.model_validate_json(response.content)
        except ValidationError as exc:
            raise PacificCliError(
                f"{url} is not a protected resource document: {exc}"
            ) from exc
        # RFC 9728 §3.3: a document naming another resource is not this one's,
        # whatever served it. Compared without a trailing slash, the one
        # spelling difference the broker also accepts.
        if document.resource.rstrip("/") != resource_url.rstrip("/"):
            raise PacificCliError(
                f"{url} describes {document.resource}, not {resource_url}"
            )
        return document

    def _authorize(
        self,
        server: PacificCliOAuthMetadata,
        *,
        resource: str,
        scopes: Sequence[str],
        open_browser: PacificCliBrowserOpener,
    ) -> PacificCliOAuthCredential:
        """The authorization code grant with PKCE on a loopback redirect, for one resource."""
        with PacificCliLoopbackListener() as listener:
            redirect_uri = listener.redirect_uri
            client_id = self._register(server, redirect_uri=redirect_uri)
            pkce = PacificCliPkce.generate()
            state = secrets.token_urlsafe(PACIFIC_CLI_OAUTH_STATE_ENTROPY_BYTES)
            request = {
                "response_type": PACIFIC_CLI_OAUTH_RESPONSE_TYPE,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": pkce.challenge,
                "code_challenge_method": PACIFIC_CLI_PKCE_METHOD,
                "resource": resource,
            }
            if scopes:
                request["scope"] = " ".join(
                    dict.fromkeys([*PACIFIC_CLI_OAUTH_IDENTITY_SCOPES, *scopes])
                )
            query = urlencode(request)
            open_browser(url=f"{server.authorization_endpoint}?{query}")
            callback = listener.wait(timeout=self._settings.login_timeout)
        code = self._accepted_code(callback, server=server, state=state)
        tokens = self._token(
            server.token_endpoint,
            form={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": pkce.verifier,
                "resource": resource,
            },
        )
        return PacificCliOAuthCredential(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            expires_at=tokens.expires_at,
            client_id=client_id,
            issuer=server.issuer,
            token_endpoint=server.token_endpoint,
            revocation_endpoint=server.revocation_endpoint,
            resource=resource,
        )

    @staticmethod
    def _well_known(url: str, *, path: str) -> str:
        """``path`` placed as RFC 8414 and RFC 9728 place it: after the host, before any path.

        For an origin with no path, as Pacific's API is, this is the origin
        followed by ``path``, which is what discovery has always requested.
        """
        parts = urlsplit(url)
        tail = parts.path.rstrip("/")
        return f"{parts.scheme}://{parts.netloc}{path}{tail}"

    def refresh(
        self, credential: PacificCliOAuthCredential
    ) -> PacificCliOAuthCredential:
        """A renewed session. The refresh token rotates, so the old credential is dead after this."""
        return credential.renewed(
            self._token(
                credential.token_endpoint,
                form={
                    "grant_type": "refresh_token",
                    "refresh_token": credential.refresh_token.get_secret_value(),
                    "client_id": credential.client_id,
                    "resource": credential.resource,
                },
            )
        )

    def revoke(self, credential: PacificCliOAuthCredential) -> bool:
        """Revoke the session at the broker; False when the broker offers no revocation."""
        if credential.revocation_endpoint is None:
            return False
        for token in (credential.refresh_token, credential.access_token):
            response = self._http.post(
                credential.revocation_endpoint,
                data={
                    "token": token.get_secret_value(),
                    "client_id": credential.client_id,
                },
            )
            self._raise_for_error(response, step="revoke the session")
        return True

    def _register(
        self, server: PacificCliOAuthMetadata, *, redirect_uri: str
    ) -> PacificCliOAuthClientId:
        """RFC 7591 registration of a public client for this one redirect."""
        if server.registration_endpoint is None:
            raise PacificCliError(
                "The server's sign-in does not register command-line clients; "
                "use an API key instead: `pacific auth set-key`"
            )
        request = PacificCliClientRegistration(
            client_name=PACIFIC_CLI_OAUTH_CLIENT_NAME,
            redirect_uris=[redirect_uri],
            grant_types=list(PACIFIC_CLI_OAUTH_GRANT_TYPES),
            response_types=[PACIFIC_CLI_OAUTH_RESPONSE_TYPE],
            token_endpoint_auth_method=PACIFIC_CLI_OAUTH_TOKEN_ENDPOINT_AUTH_METHOD,
        )
        response = self._http.post(
            server.registration_endpoint, json=request.model_dump(mode="json")
        )
        self._raise_for_error(response, step="register the CLI")
        return PacificCliRegisteredClient.model_validate_json(
            response.content
        ).client_id

    @staticmethod
    def _accepted_code(
        callback: PacificCliLoopbackCallback,
        *,
        server: PacificCliOAuthMetadata,
        state: str,
    ) -> str:
        """The code, once the callback is shown to answer this request from this server."""
        if callback.error is not None:
            reason = (
                f" ({callback.error_description})" if callback.error_description else ""
            )
            raise PacificCliError(f"Sign-in was refused: {callback.error}{reason}")
        if callback.state is None or not hmac.compare_digest(callback.state, state):
            raise PacificCliError(
                "The browser returned a response to a different sign-in; run "
                "`pacific auth login` again"
            )
        # RFC 9207: compared as strings with the issuer the document named.
        if callback.iss is not None and callback.iss != server.issuer:
            raise PacificCliError(
                f"The sign-in came back from {callback.iss}, not {server.issuer}"
            )
        if (
            callback.iss is None
            and server.authorization_response_iss_parameter_supported
        ):
            raise PacificCliError(
                "The sign-in response did not say which server sent it"
            )
        if callback.code is None:
            raise PacificCliError("The browser came back without an authorization code")
        return callback.code

    def _token(self, endpoint: str, *, form: dict[str, str]) -> PacificCliOAuthTokens:
        """One token request; a refused refresh is a sign-in to repeat, not a fault."""
        response = self._http.post(endpoint, data=form)
        error = self._oauth_error(response)
        if error is not None and error.error == PACIFIC_CLI_OAUTH_INVALID_GRANT:
            raise PacificCliSessionEndedError(
                "Your session has ended; sign in again with `pacific auth login`"
            )
        self._raise_for_error(response, step="get a token")
        token = PacificCliTokenResponse.model_validate_json(response.content)
        if token.expires_in is None or token.refresh_token is None:
            raise PacificCliError(
                "The server's token has no expiry or refresh token, so the CLI "
                "could not keep the session alive"
            )
        return PacificCliOAuthTokens(
            access_token=SecretStr(token.access_token),
            refresh_token=SecretStr(token.refresh_token),
            expires_at=datetime.now(UTC) + timedelta(seconds=token.expires_in),
        )

    @staticmethod
    def _oauth_error(response: httpx.Response) -> PacificCliOAuthErrorBody | None:
        """The RFC 6749 error a failed response carries, if it carries one."""
        if not response.is_error:
            return None
        try:
            return PacificCliOAuthErrorBody.model_validate_json(response.content)
        except ValidationError:
            return None

    def _raise_for_error(self, response: httpx.Response, *, step: str) -> None:
        if not response.is_error:
            return
        error = self._oauth_error(response)
        if error is None:
            detail = response.text[:500]
        elif error.error_description:
            detail = f"{error.error}: {error.error_description}"
        else:
            detail = error.error
        raise PacificCliError(
            f"Could not {step} ({response.status_code} from {response.request.url}): {detail}"
        )
