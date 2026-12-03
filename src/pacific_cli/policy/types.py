"""What the CLI reads from and sends to ``/public/v1/policy``.

The server is the only validator of a policy object: a file is sent as written,
and the CLI reads just its kind, name and version, so a field the CLI has never
heard of still reaches the server. ``contract_test.py`` holds each response
model to the schema of the same name in ``docs/api/public_api_openapi.json``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import NewType

from pydantic import BaseModel, ConfigDict, Field

#: A policy object's name; an agent's is its agent_id.
PacificCliPolicyName = NewType("PacificCliPolicyName", str)
#: What the attachment routes take: a user's or group's Pacific id, an agent's
#: agent_id, a service's name.
PacificCliPrincipalId = NewType("PacificCliPrincipalId", str)


class PacificCliPolicyKind(StrEnum):
    """``PolicyKindSegment``: a kind as it appears in a route."""

    PERMISSION_POLICIES = "permission-policies"
    AGENTS = "agents"
    SERVICES = "services"
    RESOURCE_SETS = "resource-sets"


class PacificCliPolicyObjectKind(StrEnum):
    """An object's ``kind`` as a document writes it; the server reads it in any case."""

    PERMISSION_POLICY = "PermissionPolicy"
    AGENT = "Agent"
    SERVICE = "Service"
    RESOURCE_SET = "ResourceSet"

    @classmethod
    def _missing_(cls, value: object) -> PacificCliPolicyObjectKind | None:
        if not isinstance(value, str):
            return None
        return next((kind for kind in cls if kind.value.lower() == value.lower()), None)

    @property
    def route(self) -> PacificCliPolicyKind:
        """The route segment objects of this kind are written under."""
        match self:
            case PacificCliPolicyObjectKind.PERMISSION_POLICY:
                return PacificCliPolicyKind.PERMISSION_POLICIES
            case PacificCliPolicyObjectKind.AGENT:
                return PacificCliPolicyKind.AGENTS
            case PacificCliPolicyObjectKind.SERVICE:
                return PacificCliPolicyKind.SERVICES
            case PacificCliPolicyObjectKind.RESOURCE_SET:
                return PacificCliPolicyKind.RESOURCE_SETS


class PacificCliPrincipalKind(StrEnum):
    """``PolicyPrincipalKind``: what a policy can be attached to."""

    USER = "user"
    GROUP = "group"
    AGENT = "agent"
    SERVICE = "service"


class PacificCliAccessKind(StrEnum):
    """``PolicyEffectiveAccessKind``: who effective access is shown for."""

    USER = "user"
    AGENT = "agent"

    @property
    def principal(self) -> PacificCliPrincipalKind:
        return PacificCliPrincipalKind(self.value)


class PacificCliPolicyMetadata(BaseModel):
    """``PolicyEnvelopeMetadata``: an object's name and the version it was read at."""

    model_config = ConfigDict(frozen=True, extra="allow")

    name: PacificCliPolicyName = Field(..., description="The object's name")
    description: str | None = Field(None, description="What it is for")
    version: int | None = Field(
        None, description="The version read; absent on create, required on update"
    )


class PacificCliPolicyStatus(BaseModel):
    """``PolicyObjectStatus``: server-kept state."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    active: bool = Field(..., description="The kill switch")


class PacificCliPolicyObject(BaseModel):
    """``PolicyEnvelope``: a policy object as written and as read.

    ``extra="allow"`` keeps ``api_version``, ``spec`` and anything else exactly
    as the file or the server had them.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    kind: PacificCliPolicyObjectKind = Field(..., description="The object's kind")
    metadata: PacificCliPolicyMetadata = Field(..., description="Name and version")
    status: PacificCliPolicyStatus | None = Field(
        None, description="Server-kept; ignored on write"
    )


class PacificCliPolicyPage(BaseModel):
    """``PolicyListPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliPolicyObject] = Field(..., description="The objects, by name")
    next_cursor: str | None = Field(None, description="Null at the end")


class PacificCliPrincipal(BaseModel):
    """``PolicyPrincipalView``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: PacificCliPrincipalKind = Field(
        ..., description="user, group, agent or service"
    )
    id: PacificCliPrincipalId = Field(
        ..., description="What the attachment routes take"
    )
    prn: str = Field(..., description="What a policy names it by")
    name: str = Field(..., description="Its display name")
    email: str | None = Field(
        None, description="A user's email, shown to administrators"
    )


class PacificCliPrincipalPage(BaseModel):
    """``PolicyPrincipalPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliPrincipal] = Field(..., description="One page, by id")
    next_cursor: str | None = Field(None, description="Null on the last page")


class PacificCliEnforcementScope(BaseModel):
    """``PolicyEnforcementScope``: what the organization applies statements to now."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    surfaces: list[str] = Field(
        default_factory=list, description="Surfaces whose statements apply now"
    )
    document_statements_enforced: bool = Field(
        False, description="Whether document statements apply to reads now"
    )


class PacificCliAttachment(BaseModel):
    """``PolicyAttachmentView``: a policy attached to a target."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    policy: str = Field(..., description="prn:policy:<name>")
    target: str = Field(
        ..., description="A principal PRN, organization, or connector:<id>"
    )
    enforcement_scope: PacificCliEnforcementScope | None = Field(
        None, description="What the organization applies now"
    )


class PacificCliAttachmentList(BaseModel):
    """``PolicyAttachmentList``: what applies to a principal, and through what."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliAttachment] = Field(..., description="Each attachment")
    enforcement_scope: PacificCliEnforcementScope | None = Field(
        None, description="What the organization applies now"
    )


class PacificCliDetached(BaseModel):
    """``PolicyDetachResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    policy: str = Field(..., description="prn:policy:<name>")
    target: str = Field(..., description="What it was detached from")


class PacificCliDeleted(BaseModel):
    """``PolicyDeleteResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: str = Field(..., description="The object's kind")
    name: str = Field(..., description="The object's name")


class PacificCliPolicyMe(BaseModel):
    """``PolicyMe``: the caller as the policy engine sees them."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    principal: PacificCliPrincipal = Field(..., description="The calling person")
    is_admin: bool = Field(..., description="Whether they administer the organization")
    groups: list[PacificCliPrincipal] = Field(..., description="Their directory groups")
    policies: PacificCliAttachmentList = Field(..., description="What applies to them")


class PacificCliPolicyIssue(BaseModel):
    """``PolicyValidationIssue``: one thing wrong with an object."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    path: str = Field(..., description="JSON Pointer to the problem")
    code: str = Field(..., description="A stable code")
    message: str = Field(..., description="What is wrong")
    suggestions: list[str] = Field(
        default_factory=list, description="What would fix it"
    )


class PacificCliPolicyErrorBody(BaseModel):
    """``PolicyErrorBody``: every refusal the policy routes answer with."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    error: str = Field(..., description="The error code")
    message: str = Field(..., description="What happened")
    errors: list[PacificCliPolicyIssue] | None = Field(None, description="Each error")
    warnings: list[PacificCliPolicyIssue] | None = Field(
        None, description="Each warning"
    )
    latest: int | None = Field(
        None, description="The latest version, on version_conflict"
    )
    references: list[str] | None = Field(None, description="What still uses the object")


class PacificCliAccessRefusal(BaseModel):
    """``PolicyAccessRefusal``: one identity of the call that did not allow it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    identity: str = Field(..., description="user, agent or initiator")
    outcome: str = Field(
        ..., description="deny, not_granted, held, missing_pass or evaluation_error"
    )
    statements: list[str] = Field(
        default_factory=list, description="policy/sid of each statement that decided"
    )


class PacificCliToolAccess(BaseModel):
    """``PolicyToolAccessView``: one tool and what the policies answer a call to it.

    ``decision`` is kept as text, so an answer the server adds still prints.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., description="The tool's name under its connector")
    decision: str = Field(
        ..., description="allowed, needs_approval, refused or not_judged"
    )
    steps: list[str] = Field(
        default_factory=list, description="When needs_approval, what would allow it"
    )
    refused_by: list[PacificCliAccessRefusal] = Field(
        default_factory=list, description="Each identity that did not allow it"
    )


class PacificCliConnectorAccess(BaseModel):
    """``PolicyConnectorAccessView``: one connector's tools, by what they declare."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    connector_id: str = Field(..., description="The connector's id")
    name: str = Field(..., description="Its display name")
    connected: bool = Field(
        ..., description="False when its tools need the person's own connection"
    )
    read: list[PacificCliToolAccess] = Field(default_factory=list)
    write: list[PacificCliToolAccess] = Field(default_factory=list)
    destructive: list[PacificCliToolAccess] = Field(default_factory=list)
    undeclared: list[PacificCliToolAccess] = Field(default_factory=list)

    def tools(self) -> list[tuple[str, PacificCliToolAccess]]:
        """Each tool with what it declares: read, write, destructive or undeclared."""
        return [
            (declares, tool)
            for declares, tools in (
                ("read", self.read),
                ("write", self.write),
                ("destructive", self.destructive),
                ("undeclared", self.undeclared),
            )
            for tool in tools
        ]


class PacificCliEffectiveAccess(BaseModel):
    """``PolicyEffectiveAccess``: what a person or an agent can do with each connector's tools."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: PacificCliAccessKind = Field(..., description="user or agent")
    id: str = Field(..., description="The user's id, or the agent's agent_id")
    acting_user_id: str = Field(..., description="Whose access the tools run under")
    initiator_user_id: str | None = Field(
        None, description="For an agent: the person starting its calls"
    )
    enforced: bool = Field(
        ..., description="False: decisions say what the policies would answer"
    )
    policy_revision: int | None = Field(
        ..., description="The revision the decisions were computed at"
    )
    connectors: list[PacificCliConnectorAccess] = Field(
        default_factory=list, description="Every connector of the organization"
    )
