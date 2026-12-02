"""What the CLI reads from and sends to ``/public/v1/policy``.

The server is the only validator of a policy object: a file is sent as written,
and the CLI reads just its kind, name and version, so a field the CLI has never
heard of still reaches the server. ``contract_test.py`` holds each response
model to the schema of the same name in ``openapi/public_api_openapi.json``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import NewType
from uuid import UUID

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


class PacificCliDocumentAction(StrEnum):
    """``PolicyDocumentAction``: what a person does to a document, as a policy names it."""

    SEARCH = "document:Search"
    READ = "document:Read"
    EXTRACT = "document:Extract"
    EXPORT = "document:Export"
    INGEST = "document:Ingest"
    SHARE = "document:Share"
    WRITE = "document:Write"


class PacificCliSimulateMode(StrEnum):
    """``PolicySimulateMode``: what a simulation judges; documents only, today."""

    DOCUMENT = "document"


class PacificCliSimulateRequest(BaseModel):
    """``PolicySimulateRequest``: the server forbids any other field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: PacificCliSimulateMode = Field(..., description="Always document")
    as_user_id: UUID | None = Field(None, description="The person; None is yourself")
    action: PacificCliDocumentAction = Field(..., description="The action judged")
    document_prns: list[str] | None = Field(
        None, description="Documents to judge; None samples what you can read"
    )
    limit: int | None = Field(None, ge=1, description="How many to sample")
    candidate_policies: list[PacificCliPolicyObject] | None = Field(
        None, description="Unsaved PermissionPolicy objects judged with the active ones"
    )


class PacificCliSimulatedVerdict(BaseModel):
    """``PolicySimulatedVerdict``: one answer, and the statements that decided it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    allowed: bool = Field(..., description="Whether it is allowed")
    statements: list[str] = Field(
        ..., description="policy/sid of the deciding statements"
    )


class PacificCliSimulatedDocument(BaseModel):
    """``PolicySimulatedDocument``: one judged document."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    prn: str = Field(..., description="prn:document:<store>/<id>")
    active: PacificCliSimulatedVerdict = Field(
        ..., description="Under the active policies"
    )
    with_candidates: PacificCliSimulatedVerdict | None = Field(
        None, description="With the candidate policies added; None without them"
    )


class PacificCliSimulation(BaseModel):
    """``PolicySimulateResponse``: every judged document, and the counts."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    as_user_id: UUID = Field(..., description="The person judged")
    action: PacificCliDocumentAction = Field(..., description="The action judged")
    policy_revision: int = Field(..., description="The active policies' revision")
    evaluated: int = Field(..., description="Documents judged")
    allowed: int = Field(
        ..., description="Allowed, with the candidates added when there are any"
    )
    denied: int = Field(
        ..., description="Denied, with the candidates added when there are any"
    )
    documents: list[PacificCliSimulatedDocument] = Field(
        ..., description="Each judged document, in id order"
    )
    skipped_prns: list[str] = Field(
        ..., description="Named documents that were not judged"
    )

    @property
    def allowed_under_active(self) -> int:
        """How many the active policies alone allow."""
        return sum(1 for document in self.documents if document.active.allowed)
