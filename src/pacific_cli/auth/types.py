"""What the Pacific CLI keeps on disk about servers, identities and sessions."""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, NewType, Protocol, override
from urllib.parse import urlsplit
from uuid import UUID

import click
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    RootModel,
    SecretStr,
    StringConstraints,
    field_serializer,
)


def _normalized_base_url(value: str) -> str:
    """A server's origin, with no trailing slash, so paths join onto it one way."""
    candidate = value.strip()
    parsed = urlsplit(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(
            "a base URL is http(s)://host[:port], such as https://api.pacific.app"
        )
    if parsed.query or parsed.fragment:
        raise ValueError("a base URL takes no query or fragment")
    return candidate.rstrip("/")


#: Where a Pacific server answers, such as ``https://api.pacific.app``.
PacificCliBaseUrl = Annotated[str, AfterValidator(_normalized_base_url)]

#: A profile's name, as typed after ``--profile``.
PacificCliProfileName = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
]

#: Drops what another area of the CLI keeps under a profile's name. The
#: profile service calls each one when a profile is removed or repointed.
PacificCliProfileForgetter = Callable[[PacificCliProfileName], None]

#: The client id the server's OAuth broker issued this CLI at registration.
PacificCliOAuthClientId = NewType("PacificCliOAuthClientId", str)


class PacificCliError(click.ClickException):
    """A failure the person running the command can act on; printed without a traceback."""


class PacificCliSessionEndedError(PacificCliError):
    """The profile's browser session can no longer be renewed: it ended, was revoked,
    or was signed out while the command ran. A new sign-in is the fix."""


class PacificCliCredentialKind(StrEnum):
    """How a profile authenticates."""

    API_KEY = "api_key"
    OAUTH = "oauth"


class PacificCliApiKeyCredential(BaseModel):
    """An API key minted in the Pacific app, sent as the bearer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal[PacificCliCredentialKind.API_KEY] = Field(
        PacificCliCredentialKind.API_KEY, description="Always api_key"
    )
    api_key: SecretStr = Field(..., description="The key's raw value")

    @field_serializer("api_key", when_used="json")
    def _stored_secret(self, value: SecretStr) -> str:
        # Written to the owner-only credentials file, the one place this model
        # is serialized; SecretStr would otherwise store its mask.
        return value.get_secret_value()


class PacificCliOAuthTokens(BaseModel):
    """What one token response grants: the part of a session that rotates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    access_token: SecretStr = Field(..., description="The bearer the API takes")
    refresh_token: SecretStr = Field(
        ..., description="Renews the access token; rotates on every use"
    )
    expires_at: datetime = Field(..., description="When the access token stops working")

    @field_serializer("access_token", "refresh_token", when_used="json")
    def _stored_secret(self, value: SecretStr) -> str:
        # As on the API key credential: serialized only into the credentials file.
        return value.get_secret_value()

    def expires_within(self, window: timedelta, *, now: datetime) -> bool:
        """Whether the access token is gone, or will be within ``window``."""
        return self.expires_at - window <= now


class PacificCliOAuthCredential(PacificCliOAuthTokens):
    """A session from signing in in the browser, bound to the public API."""

    kind: Literal[PacificCliCredentialKind.OAUTH] = Field(
        PacificCliCredentialKind.OAUTH, description="Always oauth"
    )
    client_id: PacificCliOAuthClientId = Field(
        ..., description="The client the broker registered for this sign-in"
    )
    issuer: str = Field(..., description="The authorization server, as it named itself")
    token_endpoint: str = Field(..., description="Where the refresh grant is sent")
    revocation_endpoint: str | None = Field(
        ..., description="Where sign-out revokes the session; None if not offered"
    )
    resource: str = Field(
        ..., description="The RFC 8707 resource the token is bound to"
    )

    def renewed(self, tokens: PacificCliOAuthTokens) -> PacificCliOAuthCredential:
        """This session after a refresh: new tokens, the same client and server."""
        return self.model_copy(
            update={
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "expires_at": tokens.expires_at,
            }
        )


PacificCliCredential = Annotated[
    PacificCliApiKeyCredential | PacificCliOAuthCredential,
    Field(discriminator="kind"),
]


class PacificCliProfile(BaseModel):
    """One server a person talks to; its credential is kept apart, in the credentials file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: PacificCliBaseUrl = Field(..., description="The server's origin")
    mcp_url: PacificCliBaseUrl | None = Field(
        None,
        description="The server's MCP endpoint, such as https://mcp.pacific.app; "
        "what acting as an agent goes through",
    )
    egress_url: PacificCliBaseUrl | None = Field(
        None,
        description="The server's agent egress, such as "
        "https://agent-egress.pacific.app; where an agent run proves itself and "
        "has a stored secret used for it",
    )


class PacificCliProfiles(RootModel[dict[PacificCliProfileName, PacificCliProfile]]):
    """Profiles by name."""

    model_config = ConfigDict(frozen=True)


class PacificCliConfig(BaseModel):
    """``config.json``: the profiles and which one commands use by default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current_profile: PacificCliProfileName | None = Field(
        None, description="The profile used when none is named"
    )
    profiles: dict[PacificCliProfileName, PacificCliProfile] = Field(
        default_factory=dict, description="Each profile by name"
    )


class PacificCliCredentials(BaseModel):
    """``credentials.json``, owner-only: each profile's credential by profile name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    profiles: dict[PacificCliProfileName, PacificCliCredential] = Field(
        default_factory=dict, description="Each profile's credential"
    )
    mcp_sessions: dict[PacificCliProfileName, PacificCliOAuthCredential] = Field(
        default_factory=dict,
        description="Each profile's sign-in to its MCP endpoint, a resource of its own",
    )


class PacificCliSessionSlot(StrEnum):
    """Which of a profile's browser sessions: the public API's, or the MCP endpoint's."""

    API = "api"
    MCP = "mcp"


class PacificCliProfileSource(StrEnum):
    """Why a command runs as the profile it runs as."""

    FLAG = "--profile"
    ENVIRONMENT = "PACIFIC_PROFILE"
    CURRENT = "current profile"
    #: No profile chosen and no PACIFIC_BASE_URL: Pacific's cloud.
    DEFAULT = "built-in default"
    ENVIRONMENT_ONLY = "PACIFIC_BASE_URL"
    #: A sign-in made for one command and revoked after it (``pacific keys``).
    ONE_OFF_SIGN_IN = "one-off sign-in"


class PacificCliResolvedProfile(BaseModel):
    """The server and credential one command runs with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: PacificCliProfileName | None = Field(
        ..., description="The profile; None when PACIFIC_BASE_URL stands in for one"
    )
    source: PacificCliProfileSource = Field(..., description="What chose it")
    base_url: PacificCliBaseUrl = Field(..., description="The server's origin")
    credential: PacificCliCredential | None = Field(
        ..., description="How it authenticates; None when signed out"
    )
    credential_from_environment: bool = Field(
        ..., description="Whether PACIFIC_API_KEY supplied the credential"
    )
    mcp_url: PacificCliBaseUrl | None = Field(
        None, description="The MCP endpoint; None when the profile names none"
    )
    mcp_session: PacificCliOAuthCredential | None = Field(
        None, description="The MCP sign-in; None when signed out of it"
    )
    egress_url: PacificCliBaseUrl | None = Field(
        None,
        description="The agent egress: PACIFIC_EGRESS_URL, else the profile's; "
        "None when neither names one",
    )
    egress_from_environment: bool = Field(
        False,
        description="Whether PACIFIC_EGRESS_URL named the egress: one named for "
        "this command comes before a saved agent run's, the profile's own after",
    )


class PacificCliStoredProfile(BaseModel):
    """A selected profile that has a name, so a credential can be kept on it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: PacificCliProfileName = Field(..., description="The profile")
    base_url: PacificCliBaseUrl = Field(..., description="The server's origin")
    credential_from_environment: bool = Field(
        ..., description="Whether PACIFIC_API_KEY overrides what is stored"
    )
    egress_url: PacificCliBaseUrl | None = Field(
        None, description="The agent egress; None when the profile names none"
    )


class PacificCliProtectedResource(BaseModel):
    """An RFC 9728 protected resource document: the resource's own name, and who signs in for it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    resource: str = Field(
        ..., description="The resource identifier tokens are bound to"
    )
    authorization_servers: list[str] = Field(
        default_factory=list, description="The authorization servers that issue them"
    )


class PacificCliOAuthMetadata(BaseModel):
    """A server's OAuth broker, from its RFC 8414 document: the members the CLI uses.

    Endpoints are kept as the server spelled them. RFC 9207 compares the
    callback's ``iss`` with ``issuer`` by string, and a URL type would add a
    trailing slash the broker does not send.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    issuer: str = Field(..., description="The authorization server's identifier")
    authorization_endpoint: str = Field(..., description="Where the browser signs in")
    token_endpoint: str = Field(
        ..., description="Where codes and refresh tokens are exchanged"
    )
    registration_endpoint: str | None = Field(
        None, description="RFC 7591 client registration, if offered"
    )
    revocation_endpoint: str | None = Field(
        None, description="RFC 7009 revocation, if offered"
    )
    code_challenge_methods_supported: list[str] = Field(
        default_factory=list, description="PKCE methods the server takes"
    )
    authorization_response_iss_parameter_supported: bool = Field(
        False, description="Whether the callback carries `iss` (RFC 9207)"
    )


class PacificCliClientRegistration(BaseModel):
    """An RFC 7591 registration request for this one sign-in's loopback redirect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    client_name: str = Field(..., description="Shown on the consent screen")
    redirect_uris: list[str] = Field(..., description="Exactly the loopback redirect")
    grant_types: list[str] = Field(..., description="The grants the CLI uses")
    response_types: list[str] = Field(..., description="Always code")
    token_endpoint_auth_method: str = Field(
        ..., description="none: a native client holds no secret"
    )


class PacificCliRegisteredClient(BaseModel):
    """The registration response: the one member the CLI keeps."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    client_id: PacificCliOAuthClientId = Field(..., description="The registered client")


class PacificCliTokenResponse(BaseModel):
    """An RFC 6749 token response."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    access_token: str = Field(..., description="The bearer")
    token_type: str = Field(..., description="bearer")
    expires_in: int | None = Field(None, description="Seconds the access token lasts")
    refresh_token: str | None = Field(None, description="Renews the access token")
    scope: str | None = Field(None, description="What was granted")


class PacificCliPkce(BaseModel):
    """An RFC 7636 verifier and its S256 challenge, made fresh for each sign-in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verifier: str = Field(
        ..., min_length=43, max_length=128, description="Kept by the CLI"
    )
    challenge: str = Field(..., description="Sent in the authorization request")

    @classmethod
    def generate(cls) -> PacificCliPkce:
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        return cls(
            verifier=verifier,
            challenge=base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
        )


class PacificCliProbe(BaseModel):
    """What ``/public/v1/test-read`` says about the caller."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    auth_type: str = Field(..., description="How the caller authenticated")
    user_id: UUID = Field(..., description="The Pacific user the credential acts as")
    agent_identity_id: UUID | None = Field(
        None,
        description="The agent identity an agent's key acts as; null for a "
        "person's own key or sign-in",
    )


class PacificCliSignedIn(BaseModel):
    """A browser sign-in the public API has accepted, and who it signed in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credential: PacificCliOAuthCredential = Field(
        ..., description="The session to keep"
    )
    probe: PacificCliProbe = Field(..., description="Who the API says it is")


class PacificCliProbeEnvelope(BaseModel):
    """The probe routes answer inside the public API's ``{id, data}`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: PacificCliProbe = Field(..., description="The probe's answer")


class PacificCliLoopbackCallback(BaseModel):
    """The query the browser brought back to the loopback redirect."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    code: str | None = Field(None, description="The authorization code")
    state: str | None = Field(None, description="Echo of the state the CLI sent")
    iss: str | None = Field(None, description="RFC 9207 issuer of the response")
    error: str | None = Field(None, description="RFC 6749 error code, on refusal")
    error_description: str | None = Field(None, description="Why, on refusal")


class PacificCliOAuthErrorBody(BaseModel):
    """An RFC 6749 error from the token, registration or revocation endpoint."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    error: str = Field(..., description="The error code")
    error_description: str | None = Field(None, description="What happened")


class PacificCliApiError(PacificCliError):
    """The public API refused a request; ``body`` is kept so a caller can render its own shape.

    ``request_id`` is the server's ``X-Request-Id`` for the refused request,
    the id its call history and change history are keyed on.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        body: bytes,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.request_id = request_id

    def replaced(self, message: str) -> PacificCliApiError:
        """The same refusal said as ``message``: status, body and request id kept."""
        return PacificCliApiError(
            message,
            status_code=self.status_code,
            body=self.body,
            request_id=self.request_id,
        )

    @override
    def format_message(self) -> str:
        """The message, then the request id the server's histories know it by."""
        if self.request_id is None:
            return self.message
        return f"{self.message}\nrequest id: {self.request_id}"


class PacificCliReply[ModelT: BaseModel](BaseModel):
    """One answer, read two ways: the members a command shows, and the body as the server sent it.

    ``--json`` prints ``raw``, so a script sees every field the server answers,
    not only the ones the CLI's model reads.
    """

    model_config = ConfigDict(frozen=True)

    parsed: ModelT = Field(..., description="The members the CLI reads")
    raw: JsonValue = Field(..., description="The body as the server sent it")
    request_id: str | None = Field(
        None, description="The server's X-Request-Id for the request, when it sent one"
    )

    @staticmethod
    def page_items[ItemT: BaseModel](
        raw: JsonValue, parsed: list[ItemT], *, key: str = "data"
    ) -> list[PacificCliReply[ItemT]]:
        """A page's list under ``key``, each item beside its own body as served.

        An empty page may leave the list out (the page models default it), so a
        missing list with nothing parsed is an empty page, not a bad answer.
        """
        bodies = raw.get(key, []) if isinstance(raw, dict) else None
        if not isinstance(bodies, list) or len(bodies) != len(parsed):
            raise PacificCliError(
                f"The server answered a page whose {key} is not a list"
            )
        return [
            PacificCliReply[ItemT](parsed=item, raw=body)
            for item, body in zip(parsed, bodies, strict=True)
        ]


class PacificCliErrorBody(BaseModel):
    """The members of a public API refusal a generic message is built from.

    Covers FastAPI's ``detail`` (a string, or a validation or refusal object) and
    the ``error``/``message`` pair the policy routes answer with.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: JsonValue = Field(None, description="FastAPI's error detail")
    error: str | None = Field(None, description="An error code")
    message: str | None = Field(None, description="What happened")


class PacificCliUploadPart(BaseModel):
    """One file in a multipart request; the client opens it and streams it as it sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str = Field(..., description="The form field the file is sent as")
    path: Path = Field(
        ..., description="The file; its name is the name the server records"
    )


class PacificCliBrowserOpener(Protocol):
    """Shows the person the sign-in page (opens a browser, prints the link, or both)."""

    def __call__(self, *, url: str) -> None: ...
