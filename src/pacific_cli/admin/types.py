"""What the admin routes take and answer; each wire model is held to the server's schema of the same name by ``contract_test.py``."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
)


class PacificCliDummyUser(BaseModel):
    """``DummyUser``: a member an administrator made to try access policies on."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    user_id: UUID = Field(..., description="Its Pacific user id")
    name: str = Field(..., description="The name it was given")
    email: str = Field(..., description="Its address on the organization's domain")
    created_at: datetime = Field(..., description="When it was created")


class PacificCliDummyUserRequest(BaseModel):
    """``DummyUserCreateRequest``: the server forbids any other field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., description="Unique among the live dummy users")
    email_local_part: str = Field(
        ..., description="The start of its address; the server adds a suffix and domain"
    )


class PacificCliDummyUserCreated(BaseModel):
    """What ``create`` did: the dummy, and whether this call made it (201) or found it (200)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dummy: PacificCliDummyUser = Field(..., description="The live dummy user")
    created: bool = Field(
        ..., description="False when one with that name and local part already existed"
    )


class PacificCliDummyUserList(BaseModel):
    """``DummyUserList``: every live dummy user, oldest first (the server caps how many)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliDummyUser] = Field(..., description="The live dummy users")


class PacificCliDummyUsersRemoved(BaseModel):
    """``DummyUserRemoveResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    removed: list[UUID] = Field(..., description="The ids removed")


class PacificCliToolRefusal(BaseModel):
    """``ToolCallRefusalDetail``: the members the CLI reads from a gated route's 403.

    ``reason`` stays a string: the server adds reasons, and a refusal the CLI
    cannot name is still one to show.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    reason: str = Field(..., description="Why the call was refused")
    message: str | None = Field(None, description="A sentence safe to show")
    required: str | None = Field(
        None, description="insufficient_scope: the scope the credential lacks"
    )


class PacificCliToolRefusalResponse(BaseModel):
    """``ToolCallRefusalResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliToolRefusal = Field(..., description="The refusal")


class PacificCliSecretForm(StrEnum):
    """``SecretUseCredentialForm``: how a stored secret is attached to a request."""

    #: ``Authorization: Bearer VALUE``.
    BEARER = "bearer"
    #: VALUE in a header the outside system names.
    HEADER = "header"
    #: ``Authorization: Basic``: a user name, and VALUE as its password.
    BASIC = "basic"
    #: VALUE is an OAuth client's secret, exchanged for the access token sent.
    CLIENT_CREDENTIALS = "client_credentials"
    #: VALUE is a GitHub App's private key: the server signs with it for the
    #: installation token sent.
    GITHUB_APP = "github_app"


class PacificCliAgentSecretWrite(StrEnum):
    """``AgentEgressSecretWrite``: what storing a secret did."""

    CREATED = "created"
    REPLACED = "replaced"


class PacificCliAgentSecretRequest(BaseModel):
    """``AgentSecretPutRequest``: the server forbids any other field.

    ``value`` is the credential. It is held masked, so printing or dumping this
    model never shows it; :meth:`body` is the one place it is written out.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: SecretStr = Field(..., description="The credential itself")
    kind: PacificCliSecretForm = Field(..., description="How it is attached")
    destinations: list[str] = Field(
        ..., description="Every address it may be sent to: host, or host:port"
    )
    header: str | None = Field(None, description="header: the header it is sent in")
    credential_prefix: str | None = Field(
        None, description="header: what goes ahead of the value"
    )
    username: str | None = Field(None, description="basic: the user name")
    client_id: str | None = Field(
        None, description="client_credentials: the client's id"
    )
    token_url: str | None = Field(
        None, description="client_credentials: the token endpoint"
    )
    scopes: list[str] = Field(
        default_factory=list, description="client_credentials: the scopes asked for"
    )
    app_id: str | None = Field(
        None, description="github_app: the App's id, or its client id"
    )
    installation_id: int | None = Field(
        None, description="github_app: the installation a token is for"
    )
    repositories: list[str] = Field(
        default_factory=list,
        description="github_app: the repositories a token reaches, with no owner",
    )
    permissions: dict[str, str] = Field(
        default_factory=dict,
        description="github_app: what a token may do: read, write or admin of each",
    )
    expires_at: AwareDatetime | None = Field(
        None, description="When it lapses, with its offset"
    )
    description: str | None = Field(
        None,
        description="What it is for, in one line: shown to a run that may use it",
    )
    docs_url: str | None = Field(
        None,
        description="An https link to the outside system's documentation, "
        "shown the same way",
    )

    def body(self) -> dict[str, JsonValue]:
        """The request as it is sent: only what was given, and the value itself."""
        sent = self.model_dump(mode="json", exclude_none=True, exclude={"value"})
        given = {field: said for field, said in sent.items() if said not in ([], {})}
        return {**given, "value": self.value.get_secret_value()}


class PacificCliAgentSecretStored(BaseModel):
    """``AgentSecretStored``: what storing a secret answered. Never its value."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., description="The secret's name: prn:secret:NAME in a policy")
    written: PacificCliAgentSecretWrite = Field(
        ..., description="created, or replaced the one stored under that name"
    )


class PacificCliAgentSecretRemoved(BaseModel):
    """``AgentSecretRemoved``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., description="The secret that was removed")
