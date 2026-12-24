"""The CLI's wire models against the server's published OpenAPI document.

The CLI imports nothing from the server, so nothing else would notice the two
drifting apart: a renamed field, a member added to an enum, or a response
wrapped in an envelope (``/test-read`` answers ``{id, data}``, which an earlier
fake here got wrong). Each route the CLI calls is pinned to the model it parses
the answer with, and that model is held to the route's response schema:
every field it reads exists, every field it requires the server requires, and
every enum agrees member for member. ``openapi/public_api_openapi.json`` is the
part of the server's published document the CLI calls; refresh it with
``scripts/trim_openapi.py`` and a server change that breaks the CLI fails here.
"""

from __future__ import annotations

import json
import sys
import types
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Union, get_args, get_origin

import pytest
from pydantic import BaseModel, JsonValue

from pacific_cli.admin.config import (
    PACIFIC_CLI_ADMIN_READ_SCOPE,
    PACIFIC_CLI_ADMIN_WRITE_SCOPE,
    PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN,
    PACIFIC_CLI_DUMMY_USER_LIMIT,
    PACIFIC_CLI_INSUFFICIENT_SCOPE,
    PACIFIC_CLI_SECRET_STORE_UNAVAILABLE,
    PACIFIC_CLI_VALIDATION_FAILED,
)
from pacific_cli.admin.types import (
    PacificCliAgentSecretRemoved,
    PacificCliAgentSecretRequest,
    PacificCliAgentSecretStored,
    PacificCliAgentSecretWrite,
    PacificCliDummyUser,
    PacificCliDummyUserList,
    PacificCliDummyUserRequest,
    PacificCliDummyUsersRemoved,
    PacificCliSecretForm,
    PacificCliToolRefusalResponse,
)
from pacific_cli.auth.types import PacificCliProbeEnvelope
from pacific_cli.connectors.config import (
    PACIFIC_CLI_CONNECTION_ALLOWED,
    PACIFIC_CLI_CONNECTION_CALLER_CAN_ALLOW,
    PACIFIC_CLI_CONNECTION_DENIED,
    PACIFIC_CLI_CONNECTION_REQUESTS_PAGE_SIZE,
    PACIFIC_CLI_CONNECTORS_PAGE_SIZE,
    PACIFIC_CLI_TOOLS_READ_SCOPE,
    PACIFIC_CLI_TOOLS_WRITE_SCOPE,
)
from pacific_cli.connectors.types import (
    PacificCliConnectionPolicyRequestCreate,
    PacificCliConnectionPolicyRequestReceipt,
    PacificCliConnectionRefusalResponse,
    PacificCliConnectionRequest,
    PacificCliConnectionRequestCreate,
    PacificCliConnectionRequestGroup,
    PacificCliConnectionRequestsPage,
    PacificCliConnector,
    PacificCliConnectorAllowedMode,
    PacificCliConnectorPolicyReplacement,
    PacificCliConnectorPurpose,
    PacificCliConnectorsPage,
)
from pacific_cli.documents.config import (
    PACIFIC_CLI_BULK_INGEST_FILES_FIELD,
    PACIFIC_CLI_INGEST_FILE_FIELD,
    PACIFIC_CLI_INGEST_METADATA_FIELD,
    PacificCliDocumentSettings,
)
from pacific_cli.documents.types import (
    PacificCliBulkIngestReceipt,
    PacificCliDocumentsPage,
    PacificCliIngestReceipt,
    PacificCliIngestStage,
    PacificCliJob,
    PacificCliJobStatus,
)
from pacific_cli.keys.types import (
    PacificCliApiKeyList,
    PacificCliApiKeyRequest,
    PacificCliCreatedApiKey,
    PacificCliKeyLifetime,
    PacificCliKeyRefusal,
    PacificCliKeyRefusalResponse,
    PacificCliRevoked,
)
from pacific_cli.monitors.config import (
    PACIFIC_CLI_MONITORS_READ_SCOPE,
    PACIFIC_CLI_MONITORS_WRITE_SCOPE,
)
from pacific_cli.monitors.types import (
    PacificCliAddSubscribersRequest,
    PacificCliCreateMonitorRequest,
    PacificCliMonitor,
    PacificCliMonitorEventsPage,
    PacificCliMonitorPreview,
    PacificCliMonitorRefusalResponse,
    PacificCliMonitorSeverity,
    PacificCliMonitorsPage,
    PacificCliMonitorSubscribers,
)
from pacific_cli.policy.config import (
    PACIFIC_CLI_POLICY_MCP_TOS_NOT_ACCEPTED,
    PACIFIC_CLI_POLICY_NOT_FOUND,
    PACIFIC_CLI_POLICY_PAGE_SIZE,
    PACIFIC_CLI_POLICY_VERSION_CONFLICT,
    PACIFIC_CLI_POLICY_WRONG_TARGET_KIND,
)
from pacific_cli.policy.types import (
    PACIFIC_CLI_CALL_KINDS,
    PACIFIC_CLI_POLICY_ATTACH_KINDS,
    PacificCliAccessKind,
    PacificCliAttached,
    PacificCliAttachment,
    PacificCliAttachmentList,
    PacificCliCallInternalTools,
    PacificCliCallOutcome,
    PacificCliCallPage,
    PacificCliCallQuery,
    PacificCliDeleted,
    PacificCliDetached,
    PacificCliDocumentAction,
    PacificCliEffectiveAccess,
    PacificCliPolicyErrorBody,
    PacificCliPolicyKind,
    PacificCliPolicyMe,
    PacificCliPolicyObject,
    PacificCliPolicyObjectKind,
    PacificCliPolicyPage,
    PacificCliPrincipalKind,
    PacificCliPrincipalPage,
    PacificCliSimulateMode,
    PacificCliSimulateRequest,
    PacificCliSimulation,
)
from pacific_cli.schemas.config import (
    PACIFIC_CLI_ENTITIES_READ_SCOPE,
    PACIFIC_CLI_ENTITIES_WRITE_SCOPE,
)
from pacific_cli.schemas.types import (
    PacificCliEntitySchema,
    PacificCliEntitySchemaEdit,
    PacificCliEntitySchemaReceipt,
    PacificCliEntitySchemasPage,
    PacificCliEntitySchemaWrite,
    PacificCliSchemaEditsPage,
    PacificCliSchemaRefusalResponse,
)
from pacific_cli.search.types import PacificCliSearchRequest, PacificCliSearchResponse

#: The part of the server's public API document this CLI calls; refreshed by
#: ``scripts/trim_openapi.py``.
SPEC_PATH = Path(__file__).resolve().parents[2] / "openapi" / "public_api_openapi.json"
REF_PREFIX = "#/components/schemas/"
POLICY_OBJECT = "/public/v1/policy/{kind}/{name}"
SIMULATE = "/public/v1/policy/simulate"
ATTACHMENT = "/public/v1/policy/principals/{principal_kind}/{principal_id}/policies/{policy_name}"
BACKSTOP = "/public/v1/policy/backstops/{target}/policies/{policy_name}"
EFFECTIVE_ACCESS = (
    "/public/v1/policy/principals/{principal_kind}/{principal_id}/effective-access"
)
CALLS = "/public/v1/policy/calls"
KEYS = "/public/v1/keys"
KEY = "/public/v1/keys/{key_id}"
#: Every key route, each of which refuses a caller that may not manage keys.
KEY_ROUTES = [
    ("get", KEYS),
    ("post", KEYS),
    ("delete", KEY),
]
DUMMY_USERS = "/public/v1/admin/dummy-users"
DUMMY_USER = "/public/v1/admin/dummy-users/{user_id}"
#: Every dummy-user route, each of which answers a refusal in the policy error body.
DUMMY_USER_ROUTES = [
    ("get", DUMMY_USERS),
    ("post", DUMMY_USERS),
    ("delete", DUMMY_USERS),
    ("delete", DUMMY_USER),
]
AGENT_SECRET = "/public/v1/admin/agent-secrets/{name}"
#: Both agent-secret routes, each of which answers a refusal in the policy error body.
AGENT_SECRET_ROUTES = [("put", AGENT_SECRET), ("delete", AGENT_SECRET)]
SCHEMAS = "/public/v1/entity-schemas"
SCHEMA = "/public/v1/entity-schemas/{schema_id}"
SCHEMA_HISTORY = "/public/v1/entity-schemas/{schema_id}/history"
MONITORS = "/public/v1/monitors"
CONNECTORS = "/public/v1/connections/capabilities"
CONNECTION_REQUESTS = "/public/v1/connections/requests"
CONNECTION_CANCEL = "/public/v1/connections/requests/{request_id}/cancel"
CONNECTION_POLICY = "/public/v1/connections/policy"
CONNECTION_POLICY_REQUESTS = "/public/v1/connections/policy/requests"
MONITOR = "/public/v1/monitors/{monitor_id}"
MONITOR_PREVIEW = "/public/v1/monitors/preview"
MONITOR_EVENTS = "/public/v1/monitors/{monitor_id}/events"
MONITOR_SUBSCRIBERS = "/public/v1/monitors/{monitor_id}/subscribers"
#: Every route the CLI calls under the schema and monitor groups; each 403 is
#: the scope gate's refusal.
SCHEMA_AND_MONITOR_ROUTES = [
    ("get", SCHEMAS),
    ("post", SCHEMAS),
    ("get", SCHEMA),
    ("patch", SCHEMA),
    ("get", SCHEMA_HISTORY),
    ("get", MONITORS),
    ("post", MONITORS),
    ("post", MONITOR_PREVIEW),
    ("get", MONITOR),
    ("delete", MONITOR),
    ("get", MONITOR_EVENTS),
    ("post", MONITOR_SUBSCRIBERS),
]

#: (method, path, status) -> the model the CLI parses that answer with.
RESPONSES: list[tuple[str, str, str, type[BaseModel]]] = [
    ("post", "/public/v1/ingest", "202", PacificCliIngestReceipt),
    ("post", "/public/v1/ingest/bulk", "202", PacificCliBulkIngestReceipt),
    ("get", "/public/v1/jobs/{job_id}", "200", PacificCliJob),
    ("get", "/public/v1/documents", "200", PacificCliDocumentsPage),
    ("get", "/public/v1/test-read", "200", PacificCliProbeEnvelope),
    ("get", "/public/v1/policy/principals/me", "200", PacificCliPolicyMe),
    ("get", "/public/v1/policy/{kind}", "200", PacificCliPolicyPage),
    ("get", POLICY_OBJECT, "200", PacificCliPolicyObject),
    ("delete", POLICY_OBJECT, "200", PacificCliDeleted),
    ("put", POLICY_OBJECT, "409", PacificCliPolicyErrorBody),
    ("put", POLICY_OBJECT, "422", PacificCliPolicyErrorBody),
    ("post", SIMULATE, "200", PacificCliSimulation),
    # The simulate refusals the CLI renders in the policy API's own terms.
    *[
        ("post", SIMULATE, status, PacificCliPolicyErrorBody)
        for status in ("400", "403", "404", "422")
    ],
    (
        "get",
        "/public/v1/policy/principals/{principal_kind}",
        "200",
        PacificCliPrincipalPage,
    ),
    (
        "get",
        "/public/v1/policy/principals/{principal_kind}/{principal_id}/policies",
        "200",
        PacificCliAttachmentList,
    ),
    ("put", ATTACHMENT, "200", PacificCliAttached),
    ("delete", ATTACHMENT, "200", PacificCliDetached),
    ("put", BACKSTOP, "200", PacificCliAttached),
    ("delete", BACKSTOP, "200", PacificCliDetached),
    ("get", EFFECTIVE_ACCESS, "200", PacificCliEffectiveAccess),
    ("get", EFFECTIVE_ACCESS, "404", PacificCliPolicyErrorBody),
    ("get", CALLS, "200", PacificCliCallPage),
    ("get", CALLS, "400", PacificCliPolicyErrorBody),
    ("get", KEYS, "200", PacificCliApiKeyList),
    ("post", KEYS, "201", PacificCliCreatedApiKey),
    ("delete", KEY, "200", PacificCliRevoked),
    # The CLI reads a refusal to decide whether to sign in once more.
    *[
        (method, path, status, PacificCliKeyRefusalResponse)
        for method, path in KEY_ROUTES
        for status in ("401", "403")
    ],
    # Also what the MCP tool search_content answers: it is this route.
    ("post", "/public/v1/search/content", "200", PacificCliSearchResponse),
    # 201 when the call made it, 200 when it already existed.
    ("post", DUMMY_USERS, "201", PacificCliDummyUser),
    ("post", DUMMY_USERS, "200", PacificCliDummyUser),
    ("get", DUMMY_USERS, "200", PacificCliDummyUserList),
    ("delete", DUMMY_USERS, "200", PacificCliDummyUsersRemoved),
    ("delete", DUMMY_USER, "200", PacificCliDummyUsersRemoved),
    # A 403 is the admin check's error body or the scope gate's refusal.
    *[
        (method, path, status, PacificCliPolicyErrorBody)
        for method, path in DUMMY_USER_ROUTES
        for status in ("403", "404", "409", "422")
    ],
    *[
        (method, path, "403", PacificCliToolRefusalResponse)
        for method, path in DUMMY_USER_ROUTES
    ],
    # 201 when nothing was stored under the name, 200 when one was replaced.
    ("put", AGENT_SECRET, "201", PacificCliAgentSecretStored),
    ("put", AGENT_SECRET, "200", PacificCliAgentSecretStored),
    ("delete", AGENT_SECRET, "200", PacificCliAgentSecretRemoved),
    # 422: not a secret the server can use. 503: it cannot store one.
    *[
        (method, path, status, PacificCliPolicyErrorBody)
        for method, path in AGENT_SECRET_ROUTES
        for status in ("403", "422", "503")
    ],
    ("delete", AGENT_SECRET, "404", PacificCliPolicyErrorBody),
    *[
        (method, path, "403", PacificCliToolRefusalResponse)
        for method, path in AGENT_SECRET_ROUTES
    ],
    ("get", SCHEMAS, "200", PacificCliEntitySchemasPage),
    ("post", SCHEMAS, "200", PacificCliEntitySchemaReceipt),
    ("get", SCHEMA, "200", PacificCliEntitySchema),
    ("patch", SCHEMA, "200", PacificCliEntitySchema),
    ("patch", SCHEMA, "409", PacificCliSchemaRefusalResponse),
    ("get", SCHEMA_HISTORY, "200", PacificCliSchemaEditsPage),
    ("get", MONITORS, "200", PacificCliMonitorsPage),
    ("post", MONITORS, "201", PacificCliMonitor),
    ("post", MONITOR_PREVIEW, "200", PacificCliMonitorPreview),
    ("get", MONITOR, "200", PacificCliMonitor),
    ("get", MONITOR_EVENTS, "200", PacificCliMonitorEventsPage),
    ("post", MONITOR_SUBSCRIBERS, "200", PacificCliMonitorSubscribers),
    # The monitor refusals the CLI renders in the monitor routes' own terms.
    *[
        (method, path, status, PacificCliMonitorRefusalResponse)
        for method, path in (
            ("post", MONITORS),
            ("post", MONITOR_PREVIEW),
            ("post", MONITOR_SUBSCRIBERS),
        )
        for status in ("404", "422")
    ],
    ("delete", MONITOR, "404", PacificCliMonitorRefusalResponse),
    ("post", MONITORS, "409", PacificCliMonitorRefusalResponse),
    ("post", MONITOR_PREVIEW, "409", PacificCliMonitorRefusalResponse),
    *[
        (method, path, "403", PacificCliToolRefusalResponse)
        for method, path in SCHEMA_AND_MONITOR_ROUTES
    ],
    ("get", CONNECTORS, "200", PacificCliConnectorsPage),
    ("get", CONNECTION_REQUESTS, "200", PacificCliConnectionRequestsPage),
    ("post", CONNECTION_REQUESTS, "200", PacificCliConnectionRequestGroup),
    ("post", CONNECTION_CANCEL, "200", PacificCliConnectionRequest),
    (
        "post",
        CONNECTION_POLICY_REQUESTS,
        "200",
        PacificCliConnectionPolicyRequestReceipt,
    ),
    ("post", CONNECTION_POLICY_REQUESTS, "409", PacificCliConnectionRefusalResponse),
    ("put", CONNECTION_POLICY, "200", PacificCliConnector),
    *[
        (method, path, "403", PacificCliToolRefusalResponse)
        for method, path in (
            ("get", CONNECTORS),
            ("get", CONNECTION_REQUESTS),
            ("post", CONNECTION_REQUESTS),
            ("post", CONNECTION_CANCEL),
        )
    ],
]

#: (method, path) -> the model the CLI sends as that route's JSON body.
REQUESTS: list[tuple[str, str, type[BaseModel]]] = [
    ("post", KEYS, PacificCliApiKeyRequest),
    ("post", DUMMY_USERS, PacificCliDummyUserRequest),
    ("put", AGENT_SECRET, PacificCliAgentSecretRequest),
    ("post", "/public/v1/search/content", PacificCliSearchRequest),
    ("post", SIMULATE, PacificCliSimulateRequest),
    ("post", SCHEMAS, PacificCliEntitySchemaWrite),
    ("patch", SCHEMA, PacificCliEntitySchemaEdit),
    ("post", MONITORS, PacificCliCreateMonitorRequest),
    ("post", MONITOR_PREVIEW, PacificCliCreateMonitorRequest),
    ("post", MONITOR_SUBSCRIBERS, PacificCliAddSubscribersRequest),
    ("post", CONNECTION_REQUESTS, PacificCliConnectionRequestCreate),
    ("post", CONNECTION_POLICY_REQUESTS, PacificCliConnectionPolicyRequestCreate),
    ("put", CONNECTION_POLICY, PacificCliConnectorPolicyReplacement),
]

#: Fields the server always sends but its document does not list as required,
#: each with why the CLI may still require it. Shrink-only: delete an entry once
#: the server's document says required.
_METADATA_SHADOWED = (
    "PolicyEnvelopeBase declares metadata required, but the field shadows "
    "SQLModel's class-level `metadata` and the generated schema drops it from "
    "`required`; every served object has a name"
)
UNDER_DECLARED: dict[tuple[str, str], str] = {
    ("PolicyOpenSpecEnvelope-Output", "metadata"): _METADATA_SHADOWED,
    ("PolicyContentPolicyEnvelope-Output", "metadata"): _METADATA_SHADOWED,
}

#: The server's enum schemas the CLI restates, member for member.
ENUMS: list[tuple[type[StrEnum], str]] = [
    (PacificCliJobStatus, "PublicJobStatus"),
    (PacificCliIngestStage, "DocumentIngestStage"),
    (PacificCliPolicyKind, "PolicyKindSegment"),
    (PacificCliPolicyObjectKind, "PolicyObjectKind"),
    (PacificCliPrincipalKind, "PolicyPrincipalKind"),
    (PacificCliAccessKind, "PolicyEffectiveAccessKind"),
    (PacificCliCallOutcome, "PolicyCallOutcome"),
    (PacificCliCallInternalTools, "PolicyCallInternalTools"),
    (PacificCliKeyLifetime, "ApiKeyLifetime"),
    (PacificCliKeyRefusal, "ApiKeyManagementRefusal"),
    (PacificCliDocumentAction, "PolicyDocumentAction"),
    (PacificCliSimulateMode, "PolicySimulateMode"),
    (PacificCliMonitorSeverity, "MonitorSeverity"),
    (PacificCliConnectorPurpose, "ConnectorPurpose"),
    (PacificCliConnectorAllowedMode, "ConnectorAllowedMode"),
    (PacificCliSecretForm, "SecretUseCredentialForm"),
    (PacificCliAgentSecretWrite, "AgentEgressSecretWrite"),
]

#: Single values the CLI names or branches on, each with the server enum that
#: must still hold it. The CLI keeps these as strings, so a server that adds a
#: member breaks nothing, but one that renames or drops one would.
MEMBERS: list[tuple[str, str]] = [
    (PACIFIC_CLI_ADMIN_READ_SCOPE, "PatScope"),
    (PACIFIC_CLI_ADMIN_WRITE_SCOPE, "PatScope"),
    (PACIFIC_CLI_ENTITIES_READ_SCOPE, "PatScope"),
    (PACIFIC_CLI_ENTITIES_WRITE_SCOPE, "PatScope"),
    (PACIFIC_CLI_MONITORS_READ_SCOPE, "PatScope"),
    (PACIFIC_CLI_MONITORS_WRITE_SCOPE, "PatScope"),
    (PACIFIC_CLI_TOOLS_READ_SCOPE, "PatScope"),
    (PACIFIC_CLI_TOOLS_WRITE_SCOPE, "PatScope"),
    (PACIFIC_CLI_CONNECTION_ALLOWED, "ConnectionPermission"),
    (PACIFIC_CLI_CONNECTION_CALLER_CAN_ALLOW, "ConnectionPermission"),
    (PACIFIC_CLI_CONNECTION_DENIED, "ConnectionPermission"),
    (PACIFIC_CLI_INSUFFICIENT_SCOPE, "ToolCallRefusalReason"),
    (PACIFIC_CLI_DUMMY_USER_LIMIT, "PolicyErrorCode"),
    (PACIFIC_CLI_VALIDATION_FAILED, "PolicyErrorCode"),
    (PACIFIC_CLI_SECRET_STORE_UNAVAILABLE, "PolicyErrorCode"),
    (PACIFIC_CLI_POLICY_VERSION_CONFLICT, "PolicyErrorCode"),
    (PACIFIC_CLI_POLICY_NOT_FOUND, "PolicyErrorCode"),
    (PACIFIC_CLI_POLICY_WRONG_TARGET_KIND, "PolicyErrorCode"),
    *(
        (kind.object_kind.value, "PolicyAttachableKind")
        for kind in PACIFIC_CLI_POLICY_ATTACH_KINDS
    ),
    (PACIFIC_CLI_POLICY_MCP_TOS_NOT_ACCEPTED, "PolicyValidationCode"),
]


@cache
def _spec() -> JsonValue:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def _schemas() -> dict[str, dict[str, JsonValue]]:
    spec = _spec()
    assert isinstance(spec, dict)
    components = spec["components"]
    assert isinstance(components, dict)
    schemas = components["schemas"]
    assert isinstance(schemas, dict)
    return schemas  # type: ignore[return-value] -- each schema is an object


def _operation(method: str, path: str) -> dict[str, JsonValue]:
    spec = _spec()
    assert isinstance(spec, dict)
    paths = spec["paths"]
    assert isinstance(paths, dict), "the document has no paths"
    route = paths.get(path)
    assert isinstance(route, dict), f"{path} is not in the public API any more"
    operation = route.get(method)
    assert isinstance(operation, dict), (
        f"{method.upper()} {path} is not served any more"
    )
    return operation


def _refs(node: JsonValue) -> list[str]:
    """Every schema name a property points at, through anyOf, allOf and array items."""
    if isinstance(node, dict):
        found = []
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith(REF_PREFIX):
            found.append(ref.removeprefix(REF_PREFIX))
        for value in node.values():
            found.extend(_refs(value))
        return found
    if isinstance(node, list):
        return [name for item in node for name in _refs(item)]
    return []


def _objects(refs: list[str]) -> list[str]:
    """The object schemas among ``refs``, each oneOf or anyOf union read as its members."""
    found = []
    for ref in refs:
        schema = _schemas()[ref]
        if "properties" in schema:
            found.append(ref)
            continue
        found.extend(
            _objects([m for key in ("oneOf", "anyOf") for m in _refs(schema.get(key))])
        )
    return found


def _inner_types(annotation: object) -> list[object]:
    """The classes inside ``X | None``, ``list[X]`` and ``Annotated[X, ...]``."""
    origin = get_origin(annotation)
    if origin is None:
        return [annotation]
    if origin in (Union, types.UnionType, list):
        return [inner for arg in get_args(annotation) for inner in _inner_types(arg)]
    return _inner_types(get_args(annotation)[0])


def _check_model(
    model: type[BaseModel], schema_name: str, *, seen: set[tuple[str, str]]
) -> list[str]:
    """Each way ``model`` disagrees with the schema it parses, recursing into nested models."""
    if (model.__name__, schema_name) in seen:
        return []
    seen.add((model.__name__, schema_name))
    schema = _schemas()[schema_name]
    properties = schema.get("properties")
    assert isinstance(properties, dict), f"{schema_name} has no properties"
    required = schema.get("required") or []
    assert isinstance(required, list)
    problems = []
    for name, field in model.model_fields.items():
        where = f"{model.__name__}.{name} ({schema_name})"
        if name not in properties:
            problems.append(f"{where}: the server sends no such field")
            continue
        if (
            field.is_required()
            and name not in required
            and (schema_name, name) not in UNDER_DECLARED
        ):
            problems.append(f"{where}: the CLI requires it but the server may omit it")
        nested = [t for t in _inner_types(field.annotation) if isinstance(t, type)]
        targets = _refs(properties[name])
        for inner in nested:
            if issubclass(inner, BaseModel):
                matching = _objects(targets)
                if not matching:
                    problems.append(f"{where}: the server's field is not an object")
                # A union of objects: each model must match one of its schemas.
                found = [_check_model(inner, ref, seen=set(seen)) for ref in matching]
                if found and all(found):
                    problems.extend(problem for issues in found for problem in issues)
            elif issubclass(inner, StrEnum):
                enums = [ref for ref in targets if "enum" in _schemas()[ref]]
                for ref in enums:
                    problems.extend(_check_enum(inner, ref))
    return problems


def _check_enum(enum: type[StrEnum], schema_name: str) -> list[str]:
    served = _schemas()[schema_name].get("enum")
    assert isinstance(served, list)
    mine = {member.value for member in enum}
    theirs = {str(value) for value in served}
    if mine == theirs:
        return []
    return [
        f"{enum.__name__} ({schema_name}): server-only {sorted(theirs - mine)}, "
        f"CLI-only {sorted(mine - theirs)}"
    ]


@pytest.mark.parametrize(
    ("method", "path", "status", "model"),
    RESPONSES,
    ids=[f"{method.upper()} {path} {status}" for method, path, status, _ in RESPONSES],
)
def test_each_answer_the_cli_parses_matches_its_route(
    method: str, path: str, status: str, model: type[BaseModel]
) -> None:
    responses = _operation(method, path)["responses"]
    assert isinstance(responses, dict)
    answer = responses.get(status)
    assert isinstance(answer, dict), (
        f"{method.upper()} {path} no longer answers {status}"
    )
    refs = _refs(answer.get("content"))
    assert refs, f"{method.upper()} {path} {status} names no schema"
    candidates = _objects(refs)
    problems = {ref: _check_model(model, ref, seen=set()) for ref in candidates}
    assert any(not found for found in problems.values()), json.dumps(problems, indent=2)


def test_each_under_declared_field_is_still_under_declared() -> None:
    for (schema_name, field), _why in UNDER_DECLARED.items():
        required = _schemas()[schema_name].get("required") or []
        assert isinstance(required, list)
        assert field not in required, (
            f"{schema_name}.{field} is required now; delete its entry"
        )


@pytest.mark.parametrize(
    ("enum", "schema_name"), ENUMS, ids=[name for _, name in ENUMS]
)
def test_each_enum_matches_the_servers(enum: type[StrEnum], schema_name: str) -> None:
    assert _check_enum(enum, schema_name) == []


@pytest.mark.parametrize(("value", "schema_name"), MEMBERS, ids=[v for v, _ in MEMBERS])
def test_each_value_the_cli_names_is_one_the_server_defines(
    value: str, schema_name: str
) -> None:
    served = _schemas()[schema_name].get("enum")
    assert isinstance(served, list)
    assert value in served, f"{schema_name} no longer has {value!r}: {served}"


@pytest.mark.parametrize(
    ("method", "path", "model"),
    REQUESTS,
    ids=[f"{method.upper()} {path}" for method, path, _ in REQUESTS],
)
def test_each_body_the_cli_sends_is_one_the_route_takes(
    method: str, path: str, model: type[BaseModel]
) -> None:
    """The key routes forbid unknown fields, so a renamed one is a 422, not an ignored field."""
    body = _operation(method, path)["requestBody"]
    assert isinstance(body, dict)
    refs = _refs(body["content"])
    assert len(refs) == 1, f"{method.upper()} {path} takes {refs}"
    schema = _schemas()[refs[0]]
    properties = schema["properties"]
    assert isinstance(properties, dict)
    required = schema.get("required") or []
    assert isinstance(required, list)
    sent = set(model.model_fields)
    assert sent <= set(properties), f"not taken: {sorted(sent - set(properties))}"
    always_sent = {
        name for name, field in model.model_fields.items() if field.is_required()
    }
    assert set(map(str, required)) <= always_sent, (
        f"the route requires {sorted(set(map(str, required)) - always_sent)}"
    )


def test_upload_sends_the_fields_the_ingest_routes_read() -> None:
    def form_fields(path: str) -> set[str]:
        content = _operation("post", path)["requestBody"]
        assert isinstance(content, dict)
        schema = content["content"]["multipart/form-data"]["schema"]  # type: ignore[index] -- the documented form
        return set(schema["properties"])  # type: ignore[index] -- an object schema

    assert {
        PACIFIC_CLI_INGEST_FILE_FIELD,
        PACIFIC_CLI_INGEST_METADATA_FIELD,
    } <= form_fields("/public/v1/ingest")
    assert {
        PACIFIC_CLI_BULK_INGEST_FILES_FIELD,
        PACIFIC_CLI_INGEST_METADATA_FIELD,
    } <= form_fields("/public/v1/ingest/bulk")


@pytest.mark.parametrize(
    ("method", "path", "names", "page_size"),
    [
        (
            "get",
            "/public/v1/documents",
            {"limit", "cursor"},
            PacificCliDocumentSettings().documents_page_size,
        ),
        (
            "get",
            "/public/v1/policy/{kind}",
            {"limit", "cursor"},
            PACIFIC_CLI_POLICY_PAGE_SIZE,
        ),
        (
            "get",
            "/public/v1/policy/principals/{principal_kind}",
            {"q", "limit", "cursor"},
            PACIFIC_CLI_POLICY_PAGE_SIZE,
        ),
        (
            "get",
            CONNECTORS,
            {"limit", "cursor", "connector_id", "connected_only"},
            PACIFIC_CLI_CONNECTORS_PAGE_SIZE,
        ),
        (
            "get",
            CONNECTION_REQUESTS,
            {"limit", "cursor"},
            PACIFIC_CLI_CONNECTION_REQUESTS_PAGE_SIZE,
        ),
        ("put", POLICY_OBJECT, {"activate", "dry_run"}, None),
        ("put", BACKSTOP, {"kind"}, None),
        ("delete", BACKSTOP, {"kind"}, None),
        (
            "get",
            CALLS,
            set(PacificCliCallQuery.model_fields),
            PACIFIC_CLI_POLICY_PAGE_SIZE,
        ),
    ],
)
def test_query_parameters_the_cli_sends_exist_and_pages_fit(
    method: str, path: str, names: set[str], page_size: int | None
) -> None:
    parameters = _operation(method, path).get("parameters") or []
    assert isinstance(parameters, list)
    declared = {
        str(parameter["name"]): parameter
        for parameter in parameters
        if isinstance(parameter, dict) and parameter.get("in") == "query"
    }
    assert names <= set(declared), f"not declared: {sorted(names - set(declared))}"
    if page_size is not None:
        maxima = [
            option["maximum"]
            for option in _limit_options(declared["limit"])
            if "maximum" in option
        ]
        assert maxima and page_size <= min(maxima), (
            f"page size {page_size} exceeds {maxima}"
        )


def _limit_options(parameter: JsonValue) -> list[dict[str, JsonValue]]:
    assert isinstance(parameter, dict)
    schema = parameter["schema"]
    assert isinstance(schema, dict)
    options = schema.get("anyOf", [schema])
    assert isinstance(options, list)
    return [option for option in options if isinstance(option, dict)]


@pytest.mark.parametrize(("method", "path"), AGENT_SECRET_ROUTES)
def test_the_secret_name_the_cli_checks_is_the_one_the_route_takes(
    method: str, path: str
) -> None:
    parameters = _operation(method, path).get("parameters") or []
    assert isinstance(parameters, list)
    schemas = [
        parameter["schema"]
        for parameter in parameters
        if isinstance(parameter, dict)
        and (parameter.get("in"), parameter.get("name")) == ("path", "name")
    ]
    assert [
        schema.get("pattern") for schema in schemas if isinstance(schema, dict)
    ] == [f"^{PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN}$"]


def test_each_call_record_kind_is_the_one_the_server_maps_to_its_schema() -> None:
    items = _schemas()["PolicyCallPage"]["properties"]["items"]["items"]  # type: ignore[index] -- the documented page
    mapping = items["discriminator"]["mapping"]  # type: ignore[index] -- a tagged union
    assert {
        kind: str(ref).removeprefix(REF_PREFIX)
        for kind, ref in mapping.items()  # type: ignore[union-attr] -- an object
    } == {
        kind: model.__name__.replace("PacificCli", "Policy")
        for kind, model in PACIFIC_CLI_CALL_KINDS.items()
    }
    for kind, model in PACIFIC_CLI_CALL_KINDS.items():
        assert model.model_fields["kind"].default == kind


class _Leaf(BaseModel):
    a: str


class _Holder(BaseModel):
    leaf: _Leaf


def _union_of(first: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A holder whose leaf is one of two objects, the first given, the second never ``_Leaf``."""
    union = {"anyOf": [{"$ref": f"{REF_PREFIX}First"}, {"$ref": f"{REF_PREFIX}Second"}]}
    return {
        "Holder": {"properties": {"leaf": union}, "required": ["leaf"]},
        "First": first,
        "Second": {"properties": {"b": {"type": "string"}}, "required": ["b"]},
    }


@pytest.mark.parametrize(
    ("first", "broken"),
    [
        ({"properties": {"a": {"type": "string"}}, "required": ["a"]}, False),
        ({"properties": {"c": {"type": "string"}}, "required": ["c"]}, True),
        ({"properties": {"a": {"type": "string"}}}, True),
    ],
    ids=["one-object-matches", "neither-matches", "nested-field-turned-optional"],
)
def test_a_union_passes_only_when_one_of_its_objects_matches(
    monkeypatch: pytest.MonkeyPatch, first: dict[str, JsonValue], broken: bool
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_schemas", lambda: _union_of(first))
    assert bool(_check_model(_Holder, "Holder", seen=set())) is broken


def _envelope_of(first: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A holder whose leaf names a oneOf envelope, one member of it an anyOf union holding the first given."""
    return {
        "Holder": {
            "properties": {"leaf": {"$ref": f"{REF_PREFIX}Envelope"}},
            "required": ["leaf"],
        },
        "Envelope": {
            "oneOf": [{"$ref": f"{REF_PREFIX}Second"}, {"$ref": f"{REF_PREFIX}Nested"}]
        },
        "Nested": {
            "anyOf": [{"$ref": f"{REF_PREFIX}Second"}, {"$ref": f"{REF_PREFIX}First"}]
        },
        "First": first,
        "Second": {"properties": {"b": {"type": "string"}}, "required": ["b"]},
    }


@pytest.mark.parametrize(
    ("first", "broken"),
    [
        ({"properties": {"a": {"type": "string"}}, "required": ["a"]}, False),
        ({"properties": {"c": {"type": "string"}}, "required": ["c"]}, True),
    ],
    ids=["nested-member-matches", "no-member-matches"],
)
def test_a_named_envelope_is_read_as_its_members_through_nested_unions(
    monkeypatch: pytest.MonkeyPatch, first: dict[str, JsonValue], broken: bool
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_schemas", lambda: _envelope_of(first))

    assert _objects(["Envelope"]) == ["Second", "Second", "First"]
    assert bool(_check_model(_Holder, "Holder", seen=set())) is broken
