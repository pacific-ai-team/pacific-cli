"""An MCP endpoint, called as one profile's MCP sign-in over streamable HTTP.

Only what the CLI uses: ``initialize``, then ``tools/call``. Each request is one
POST; the answer comes back as JSON or as a short event stream that ends with
it, and both are read the same way. The session renews itself as the API
client's does, through the same lock, so two commands never spend one refresh
token.
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx
from pydantic import JsonValue, ValidationError

from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.sessions import PacificCliSessionRenewer
from pacific_cli.auth.types import (
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProfileName,
    PacificCliSessionSlot,
)
from pacific_cli.mcp.config import (
    PACIFIC_CLI_MCP_ACCEPT,
    PACIFIC_CLI_MCP_CLIENT_NAME,
    PACIFIC_CLI_MCP_EVENT_STREAM,
    PACIFIC_CLI_MCP_PROTOCOL_HEADER,
    PACIFIC_CLI_MCP_PROTOCOL_VERSION,
    PACIFIC_CLI_MCP_PROTOCOL_VERSIONS,
    PACIFIC_CLI_MCP_SESSION_HEADER,
    PACIFIC_CLI_MCP_USER_QUERY_ARGUMENT,
)
from pacific_cli.mcp.types import (
    PacificCliMcpInitializeResult,
    PacificCliMcpRequest,
    PacificCliMcpResponse,
    PacificCliMcpToolResult,
)


class PacificCliMcpClient:
    """Calls tools on a Pacific MCP endpoint as the profile's signed-in person."""

    def __init__(
        self,
        mcp_url: str,
        *,
        profile_name: PacificCliProfileName,
        session: PacificCliOAuthCredential,
        http: httpx.Client,
        profiles: PacificCliProfileService,
        oauth: PacificCliOAuthService,
        settings: PacificCliSettings,
        client_version: str,
    ) -> None:
        self._url = mcp_url
        self._profile_name = profile_name
        self._session = session
        self._http = http
        self._renewer = PacificCliSessionRenewer(
            profiles=profiles, oauth=oauth, settings=settings
        )
        self._client_version = client_version
        self._protocol_version: str | None = None
        self._mcp_session_id: str | None = None
        self._next_id = 0

    def call_tool(
        self, name: str, *, arguments: Mapping[str, JsonValue], user_query: str
    ) -> PacificCliMcpToolResult:
        """Call one tool for ``user_query``, the person's request in their own words.

        The query goes to the workspace's audit log beside the call. A tool that
        fails answers ``isError``, which the caller reads.
        """
        if not user_query.strip():
            raise ValueError("an MCP tool call needs the request it was made for")
        self._initialize()
        sent = {**arguments, PACIFIC_CLI_MCP_USER_QUERY_ARGUMENT: user_query}
        result = self._rpc("tools/call", {"name": name, "arguments": sent})
        try:
            return PacificCliMcpToolResult.model_validate(result)
        except ValidationError as exc:
            raise PacificCliError(
                f"{name} answered something that is not a tool result: {exc}"
            ) from exc

    def _initialize(self) -> None:
        if self._protocol_version is not None:
            return
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": PACIFIC_CLI_MCP_PROTOCOL_VERSION,
                # No elicitation: an approval link comes back in the failed
                # call's body, which the CLI shows and waits on itself.
                "capabilities": {},
                "clientInfo": {
                    "name": PACIFIC_CLI_MCP_CLIENT_NAME,
                    "version": self._client_version,
                },
            },
        )
        try:
            negotiated = PacificCliMcpInitializeResult.model_validate(result)
        except ValidationError as exc:
            raise PacificCliError(
                f"{self._url} did not answer initialize: {exc}"
            ) from exc
        if negotiated.protocol_version not in PACIFIC_CLI_MCP_PROTOCOL_VERSIONS:
            raise PacificCliError(
                f"{self._url} speaks MCP {negotiated.protocol_version}; this CLI "
                f"speaks {', '.join(sorted(PACIFIC_CLI_MCP_PROTOCOL_VERSIONS))}. "
                "Upgrade pacific-cli."
            )
        self._protocol_version = negotiated.protocol_version
        self._post(PacificCliMcpRequest(method="notifications/initialized"))

    def _rpc(self, method: str, params: dict[str, JsonValue]) -> JsonValue:
        self._next_id += 1
        request = PacificCliMcpRequest(id=self._next_id, method=method, params=params)
        response = self._post(request)
        answer = self._answer(response, request_id=self._next_id)
        if answer.error is not None:
            raise PacificCliError(
                f"{method} was refused ({answer.error.code}): {answer.error.message}"
            )
        return answer.result

    def _post(self, request: PacificCliMcpRequest) -> httpx.Response:
        """Send one message; a 401 renews the session and sends it once more."""
        response = self._send(request)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            self._session = self._renewer.renew(
                self._session, name=self._profile_name, slot=PacificCliSessionSlot.MCP
            )
            response = self._send(request)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise PacificCliError(
                f"{self._url} refused the MCP sign-in; run `pacific auth login --mcp`"
            )
        if response.is_error:
            text = response.text.strip()[:500]
            raise PacificCliError(
                f"{request.method} failed ({response.status_code} from {self._url})"
                + (f": {text}" if text else "")
            )
        session_id = response.headers.get(PACIFIC_CLI_MCP_SESSION_HEADER)
        if session_id:
            self._mcp_session_id = session_id
        return response

    def _send(self, request: PacificCliMcpRequest) -> httpx.Response:
        self._session = self._renewer.fresh(
            self._session, name=self._profile_name, slot=PacificCliSessionSlot.MCP
        )
        headers = {
            "Authorization": f"Bearer {self._session.access_token.get_secret_value()}",
            "Accept": PACIFIC_CLI_MCP_ACCEPT,
        }
        if self._protocol_version is not None:
            headers[PACIFIC_CLI_MCP_PROTOCOL_HEADER] = self._protocol_version
        if self._mcp_session_id is not None:
            headers[PACIFIC_CLI_MCP_SESSION_HEADER] = self._mcp_session_id
        return self._http.post(
            self._url,
            json=request.model_dump(mode="json", exclude_none=True),
            headers=headers,
        )

    def _answer(
        self, response: httpx.Response, *, request_id: int
    ) -> PacificCliMcpResponse:
        """The response to ``request_id``, from a JSON body or from the event stream that carries it."""
        content_type = response.headers.get("content-type", "")
        if content_type.startswith(PACIFIC_CLI_MCP_EVENT_STREAM):
            messages = self._events(response.text)
        else:
            messages = [response.text]
        for message in messages:
            try:
                answer = PacificCliMcpResponse.model_validate_json(message)
            except ValidationError:
                continue
            if answer.id == request_id and (
                answer.result is not None or answer.error is not None
            ):
                return answer
        raise PacificCliError(
            f"{self._url} sent no answer to the request it was asked "
            f"({response.status_code}, {content_type or 'no content type'})"
        )

    @staticmethod
    def _events(stream: str) -> list[str]:
        """Each server-sent event's data: its ``data:`` lines joined, as the SSE format defines."""
        events: list[str] = []
        lines: list[str] = []
        for line in [*stream.splitlines(), ""]:
            if not line:
                if lines:
                    events.append("\n".join(lines))
                    lines = []
                continue
            if line.startswith("data:"):
                lines.append(line.removeprefix("data:").removeprefix(" "))
        return events
