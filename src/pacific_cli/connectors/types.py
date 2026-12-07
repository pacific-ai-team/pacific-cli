"""What the connection routes take and answer; each wire model is held to the server's schema of the same name by ``contract_test.py``.

Purpose, permission and request state stay strings in what the CLI reads: the
server adds members, and one the CLI cannot name is still one to show. What the
CLI sends is an enum, so a value the server does not take is a usage error here.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pacific_cli.connectors.config import (
    PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS,
    PACIFIC_CLI_CONNECTION_REASON_MIN_CHARS,
    PACIFIC_CLI_POLICY_REQUEST_REASON_MIN_CHARS,
)


class PacificCliConnectorPurpose(StrEnum):
    """``ConnectorPurpose``: what a connection is for."""

    INDEX = "INDEX"
    MCP = "MCP"


class PacificCliConnectorAllowedMode(StrEnum):
    """``ConnectorAllowedMode``: what an admin lets the organization use a connector for."""

    MCP = "MCP"
    INDEXED = "INDEXED"
    BOTH = "BOTH"
    OFF = "OFF"


class PacificCliConnectionExplanation(BaseModel):
    """``ConnectionAccessExplanation``: why a purpose is or is not open, and what to do."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    message: str | None = Field(None, description="A sentence safe to show")
    next_action: str = Field(..., description="What the caller can do next")


class PacificCliConnectionCapability(BaseModel):
    """``ConnectionCapability``: one purpose of a connector, for the caller."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    purpose: str = Field(..., description="INDEX or MCP")
    permitted: bool = Field(..., description="Policy lets the caller use it")
    usable: bool = Field(..., description="The caller holds a working grant")
    needs_reconnect: bool = Field(..., description="The grant needs reconnecting")
    permission_reason: str = Field(
        ..., description="allowed, denied, or caller_can_allow"
    )
    explanation: PacificCliConnectionExplanation | None = Field(
        None, description="Why, when the purpose is not open"
    )


class PacificCliConnector(BaseModel):
    """``ConnectorConnectionCapability``: one catalog connector, for the caller."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    connector_id: str = Field(..., description="The catalog slug")
    display_name: str = Field(..., description="Its name")
    capabilities: list[PacificCliConnectionCapability] = Field(
        ..., description="Each purpose it serves"
    )

    @property
    def connected(self) -> bool:
        """The caller has connected it: a usable grant, or one that needs reconnecting."""
        return any(c.usable or c.needs_reconnect for c in self.capabilities)


class PacificCliConnectorsPage(BaseModel):
    """``ConnectorConnectionCapabilitiesResponse``: one page of the listing."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    connectors: list[PacificCliConnector] = Field(..., description="This page")
    next_cursor: str | None = Field(None, description="The next page's cursor")


class PacificCliConnectionRequestCreate(BaseModel):
    """``ConnectorConnectionRequestCreate``: what ``connect`` sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requested_work_id: UUID = Field(
        ..., description="The work waiting on access; reuse it to retry that work"
    )
    reason: str = Field(
        ...,
        min_length=PACIFIC_CLI_CONNECTION_REASON_MIN_CHARS,
        max_length=PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS,
        description="What connecting enables",
    )
    connector_id: str = Field(..., min_length=1, description="The catalog slug")
    purposes: list[PacificCliConnectorPurpose] | None = Field(
        None, description="What to connect it for (the server's default: what is open)"
    )


class PacificCliConsentLink(BaseModel):
    """``ConnectionConsentLink``: one link the user opens to consent."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    connect_url: str = Field(..., description="Where to consent")
    connector_ids: list[str] = Field(..., description="What it connects")


class PacificCliConnectionRequest(BaseModel):
    """``ConnectorConnectionRequestResponse``: a request to connect."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: UUID = Field(..., description="Its id")
    connector_id: str | None = Field(None, description="The connector it is for")
    state: str | None = Field(None, description="pending, resumed, cancelled, ...")
    reason: str = Field(..., description="What it is for")
    expires_at: datetime = Field(..., description="When it lapses")
    connect_url: str = Field(..., description="Where the user connects")
    usable_purposes: list[str] = Field(..., description="Purposes ready now")
    missing_purposes: list[str] = Field(..., description="Purposes still to connect")


class PacificCliConnectionRequestGroup(PacificCliConnectionRequest):
    """``ConnectorConnectionRequestGroupResponse``: a request, with its consent links."""

    consent_links: list[PacificCliConsentLink] = Field(
        default_factory=list,
        description="At most one per OAuth client; empty when everything is ready",
    )


class PacificCliConnectionRequestsPage(BaseModel):
    """``ConnectorConnectionRequestsResponse``: one page of the caller's requests."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    requests: list[PacificCliConnectionRequest] = Field(..., description="This page")
    next_cursor: str | None = Field(None, description="The next page's cursor")


class PacificCliConnectionPolicyRequestCreate(BaseModel):
    """``ConnectionPolicyRequestCreate``: what ``ask-admin`` sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    connector_id: str = Field(..., min_length=1, description="The catalog slug")
    purpose: PacificCliConnectorPurpose = Field(..., description="What to allow")
    reason: str = Field(
        ...,
        min_length=PACIFIC_CLI_POLICY_REQUEST_REASON_MIN_CHARS,
        max_length=PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS,
        description="The task, in your words",
    )


class PacificCliConnectionPolicyRequestReceipt(BaseModel):
    """``ConnectionPolicyRequestResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    notified_admins: int = Field(..., description="How many admins were told")
    already_requested: bool = Field(..., description="An open ask already existed")
    message: str = Field(..., description="A sentence safe to show")


class PacificCliConnectorPolicyReplacement(BaseModel):
    """``ConnectorPolicyReplacementRequest``: what ``allow`` sends; the audience is left as it is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    connector_id: str = Field(..., min_length=1, description="The catalog slug")
    allowed_mode: PacificCliConnectorAllowedMode = Field(
        ..., description="What the organization may use it for"
    )


class PacificCliConnectionRefusal(BaseModel):
    """``ConnectorConnectionRefusalDetail``: the members the CLI shows."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    code: str = Field(..., description="The refusal's code")
    message: str = Field(..., description="A sentence safe to show")
    next_step_url: str | None = Field(None, description="Where to go next")


class PacificCliConnectionRefusalResponse(BaseModel):
    """``ConnectorConnectionRefusalResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliConnectionRefusal = Field(..., description="The refusal")
