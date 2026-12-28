"""What the CLI reads from and sends to ``/public/v1/policy``.

The server is the only validator of a policy object: a file is sent as written,
and the CLI reads just its kind, name and version, so a field the CLI has never
heard of still reaches the server. ``contract_test.py`` holds each response
model to the schema of the same name in ``openapi/public_api_openapi.json``.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, NewType
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Discriminator, Field, JsonValue, Tag

#: A policy object's name; an agent's is its agent_id.
PacificCliPolicyName = NewType("PacificCliPolicyName", str)
#: What the attachment routes take: a user's or group's Pacific id, an agent's
#: agent_id, a service's or principal set's name.
PacificCliPrincipalId = NewType("PacificCliPrincipalId", str)


class PacificCliPolicyKind(StrEnum):
    """``PolicyKindSegment``: a kind as it appears in a route."""

    PERMISSION_POLICIES = "permission-policies"
    AGENTS = "agents"
    SERVICES = "services"
    RESOURCE_SETS = "resource-sets"
    PRINCIPAL_SETS = "principal-sets"
    CONTENT_POLICIES = "content-policies"
    DETECTORS = "detectors"

    @property
    def object_kind(self) -> PacificCliPolicyObjectKind:
        """The ``kind`` objects under this segment are written with."""
        return next(kind for kind in PacificCliPolicyObjectKind if kind.route is self)


class PacificCliPolicyObjectKind(StrEnum):
    """``PolicyObjectKind``: an object's ``kind`` as a document writes it; the server reads it in any case."""

    PERMISSION_POLICY = "PermissionPolicy"
    AGENT = "Agent"
    SERVICE = "Service"
    RESOURCE_SET = "ResourceSet"
    PRINCIPAL_SET = "PrincipalSet"
    CONTENT_POLICY = "ContentPolicy"
    DETECTOR = "Detector"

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
            case PacificCliPolicyObjectKind.PRINCIPAL_SET:
                return PacificCliPolicyKind.PRINCIPAL_SETS
            case PacificCliPolicyObjectKind.CONTENT_POLICY:
                return PacificCliPolicyKind.CONTENT_POLICIES
            case PacificCliPolicyObjectKind.DETECTOR:
                return PacificCliPolicyKind.DETECTORS


#: The kinds ``attach`` and ``detach`` take.
PACIFIC_CLI_POLICY_ATTACH_KINDS = (PacificCliPolicyKind.PERMISSION_POLICIES,)


class PacificCliPrincipalKind(StrEnum):
    """``PolicyPrincipalKind``: what a policy can be attached to."""

    USER = "user"
    GROUP = "group"
    AGENT = "agent"
    SERVICE = "service"
    PRINCIPAL_SET = "principal_set"


class PacificCliPrincipalRef(BaseModel):
    """A principal as ``attach`` and ``detach`` name it: its kind and the id the routes take."""

    model_config = ConfigDict(frozen=True)

    kind: PacificCliPrincipalKind = Field(..., description="The principal's kind")
    id: PacificCliPrincipalId = Field(..., description="The id the routes take")

    @property
    def prn(self) -> str:
        """``prn:<kind>:<id>``, as the backstop route takes a principal."""
        return f"prn:{self.kind.value.replace('_', '-')}:{self.id}"


class PacificCliPrincipalKindPlural(StrEnum):
    """A principal kind written as a plural, as ``pacific principals users`` takes it."""

    USERS = "users"
    GROUPS = "groups"
    AGENTS = "agents"
    SERVICES = "services"
    PRINCIPAL_SETS = "principal_sets"

    @property
    def principal(self) -> PacificCliPrincipalKind:
        return PacificCliPrincipalKind(self.value.removesuffix("s"))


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
    """``PolicyObjectStatus``: server-kept state, kept whole so ``get`` prints all of it."""

    model_config = ConfigDict(frozen=True, extra="allow")

    active: bool | None = Field(
        None, description="The kill switch; null for a kind without one"
    )


class PacificCliPolicyObject(BaseModel):
    """``PolicyEnvelope``: a policy object as written and as read.

    ``extra="allow"`` keeps ``api_version``, ``spec`` and anything else exactly
    as the file or the server had them.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    kind: PacificCliPolicyObjectKind = Field(..., description="The object's kind")
    metadata: PacificCliPolicyMetadata = Field(..., description="Name and version")
    status: PacificCliPolicyStatus | None = Field(
        None, description="Server-kept; never sent on write"
    )

    def written(self) -> PacificCliPolicyObject:
        """The object as a write or a simulation sends it: without the server-kept status."""
        return self.model_copy(update={"status": None})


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
    session_agent: PacificCliPrincipal | None = Field(
        None,
        description="The agent identity this credential acts as, when it acts as one",
    )
    policies: PacificCliAttachmentList = Field(..., description="What applies to them")
    #: The server works this one out from the organization's modes. The copy
    #: inside ``policies`` is left at its default on this route.
    enforcement_scope: PacificCliEnforcementScope | None = Field(
        None, description="What the organization applies now"
    )


class PacificCliPolicyIssue(BaseModel):
    """``PolicyValidationIssue``: one thing wrong with an object."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    path: str = Field(..., description="JSON Pointer to the problem")
    code: str = Field(..., description="A stable code")
    message: str = Field(..., description="What is wrong")
    suggestions: list[str] = Field(
        default_factory=list, description="What would fix it"
    )


class PacificCliAttached(PacificCliAttachment):
    """``PolicyAttachedView``: an attachment just made, and what the server warns it puts in force."""

    warnings: list[PacificCliPolicyIssue] = Field(
        default_factory=list, description="Each warning"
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


class PacificCliPolicyWriteReply(BaseModel):
    """What ``apply`` answers: the server's body as sent, and the request that wrote it."""

    model_config = ConfigDict(frozen=True)

    body: JsonValue = Field(
        ..., description="The written object, or the dry run's verdict"
    )
    request_id: str | None = Field(None, description="The server's X-Request-Id")


class PacificCliPolicyVersion(BaseModel):
    """``PolicyVersionSummary``: one saved version of an object."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    version: int = Field(..., description="1, 2, 3, ...")
    active: bool = Field(..., description="Whether it is the version in force")
    widening: str = Field(..., description="The server's widening label for the write")
    by: str = Field(..., description="Who wrote it")
    via: str = Field(..., description="web, api, mcp, ...")
    at: datetime = Field(..., description="When")
    change_note: str | None = Field(None, description="Why the author changed it")


class PacificCliPolicyVersionList(BaseModel):
    """``PolicyVersionList``: newest first."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliPolicyVersion] = Field(..., description="Newest first")


class PacificCliPolicyChange(BaseModel):
    """``PolicyChangeView``: one row of the organization's change history.

    ``request_id`` is the ``X-Request-Id`` of the request that made it, so a
    change is matched to the command that sent it.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    change_id: UUID = Field(..., description="The change's id")
    change: str = Field(..., description="What happened")
    kind: PacificCliPolicyObjectKind = Field(..., description="The envelope kind")
    name: PacificCliPolicyName = Field(..., description="The object's name")
    version: int | None = Field(None, description="The version written or activated")
    by: str = Field(..., description="Who made it")
    via: str = Field(..., description="web, api, mcp, ...")
    at: datetime = Field(..., description="When")
    request_id: str | None = Field(None, description="The request that made it")
    target: str | None = Field(None, description="For attach and detach, the target")


class PacificCliPolicyChangePage(BaseModel):
    """``PolicyChangePage``: newest first."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliPolicyChange] = Field(..., description="Newest first")
    next_cursor: str | None = Field(None, description="Null at the end")


class PacificCliValidationIssue(BaseModel):
    """``ValidationError``: one item of FastAPI's 422 ``detail``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    loc: list[str | int] = Field(..., description="Where the value is")
    msg: str = Field(..., description="What is wrong with it")


class PacificCliValidationErrorBody(BaseModel):
    """``HTTPValidationError``: FastAPI's answer to a request it could not read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: list[PacificCliValidationIssue] = Field(..., description="Each issue")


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
    """``PolicySimulateMode``: what a simulation judges.

    The CLI simulates documents only; the server also judges an agent's
    invocation of a stored secret and a receipt, which no command sends yet.
    """

    DOCUMENT = "document"
    INVOCATION = "invocation"
    RECEIPT = "receipt"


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
        None,
        description="Unsaved PermissionPolicy objects judged with the active ones",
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
    """``PolicyToolAccessView``: one tool and what the policies answer a call to it."""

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
    read: list[PacificCliToolAccess] = Field(
        default_factory=list, description="Tools that declare they only read"
    )
    write: list[PacificCliToolAccess] = Field(
        default_factory=list, description="Tools that declare they write"
    )
    destructive: list[PacificCliToolAccess] = Field(
        default_factory=list, description="Tools that declare they delete or overwrite"
    )
    undeclared: list[PacificCliToolAccess] = Field(
        default_factory=list, description="Tools that declare none of these"
    )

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


class PacificCliEnforcement(BaseModel):
    """What the caller's organization applies now, one answer per surface."""

    model_config = ConfigDict(frozen=True)

    tool_calls: bool = Field(
        ..., description="Whether the policies decide tool calls now"
    )
    documents: bool | None = Field(
        ...,
        description="Whether document statements apply to reads now; null when the server did not say",
    )


class PacificCliCallOutcome(StrEnum):
    """``PolicyCallOutcome``: how a call ended."""

    ALLOWED = "allowed"
    BLOCKED = "blocked"
    FAILED = "failed"


class PacificCliCallInternalTools(StrEnum):
    """``PolicyCallInternalTools``: whether call history keeps Pacific's own AI's internal tools."""

    SHOWN = "shown"
    HIDDEN = "hidden"


class PacificCliCallQuery(BaseModel):
    """The query of ``GET /policy/calls``, each field named as the route names it."""

    model_config = ConfigDict(frozen=True)

    user_id: str | None = Field(None, description="The person's id, or their email")
    agent_id: str | None = Field(None, description="The agent's agent_id")
    tool: str | None = Field(None, description="The tool, e.g. <connector>__<tool>")
    outcome: PacificCliCallOutcome | None = Field(None, description="How calls ended")
    since: str | None = Field(None, description="Calls at or after this time")
    internal_tools: PacificCliCallInternalTools | None = Field(
        None, description="hidden leaves out Pacific's own AI's internal tools"
    )
    limit: int | None = Field(None, description="Calls per page")
    cursor: str | None = Field(None, description="The page to continue from")


class PacificCliCallStatement(BaseModel):
    """``PolicyCallDecidingStatement``: a statement that decided a call."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    policy: str = Field(..., description="The policy's name")
    statement: str = Field(..., description="The statement's sid")


class PacificCliCallRequest(BaseModel):
    """``PolicyCallRequest``: the API request an API call row records."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    method: str = Field(..., description="The HTTP method")
    route: str = Field(..., description="The route called")
    status_code: int = Field(..., description="The status it answered")
    refusal_reason: str | None = Field(None, description="Why it was refused")
    refusal_message: str | None = Field(None, description="The refusal's message")


class PacificCliCallRecord(BaseModel):
    """What every call history row carries: when, how it ended, and who made it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    call_id: str = Field(..., description="The row's id")
    at: datetime = Field(..., description="When the call was made")
    outcome: str = Field(..., description="allowed, blocked or failed")
    allowed_by: str | None = Field(
        ..., description="policy, approval or own_access, when allowed"
    )
    user_id: str | None = Field(None, description="Whose access the call ran under")
    user_name: str | None = Field(None, description="That person's name")
    agent_id: str | None = Field(None, description="The agent that made it, if any")


class PacificCliToolCallRecord(PacificCliCallRecord):
    """``PolicyToolCallRecord``: a tool call, with the decision and what decided it."""

    kind: Literal["tool_call"] = "tool_call"
    tool: str = Field(..., description="The tool, as named in the call")
    decision: str = Field(..., description="The decision code, e.g. BLOCKED_BY_POLICY")
    deciding_statements: list[PacificCliCallStatement] = Field(default_factory=list)


class PacificCliApiCallRecord(PacificCliCallRecord):
    """``PolicyApiCallRecord``: a call to Pacific's API."""

    kind: Literal["api_call"] = "api_call"
    request: PacificCliCallRequest = Field(
        ..., description="The request and its answer"
    )


class PacificCliOtherCallRecord(PacificCliCallRecord):
    """A row of a kind the CLI does not know yet, printed by its common fields."""

    kind: str = "unknown"


#: The record kinds the CLI reads field by field; any other kind reads as an other record.
PACIFIC_CLI_CALL_KINDS: dict[str, type[PacificCliCallRecord]] = {
    "tool_call": PacificCliToolCallRecord,
    "api_call": PacificCliApiCallRecord,
}
_OTHER_CALL = "other"


def _call_kind(row: object) -> str:
    kind = row.get("kind") if isinstance(row, dict) else getattr(row, "kind", None)
    return kind if kind in PACIFIC_CLI_CALL_KINDS else _OTHER_CALL


PacificCliAnyCallRecord = Annotated[
    Annotated[PacificCliToolCallRecord, Tag("tool_call")]
    | Annotated[PacificCliApiCallRecord, Tag("api_call")]
    | Annotated[PacificCliOtherCallRecord, Tag(_OTHER_CALL)],
    Discriminator(_call_kind),
]


class PacificCliCallPage(BaseModel):
    """``PolicyCallPage``: one page of call history, newest first."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    items: list[PacificCliAnyCallRecord] = Field(
        ..., description="The calls on this page"
    )
    next_cursor: str | None = Field(None, description="The next page's cursor")
