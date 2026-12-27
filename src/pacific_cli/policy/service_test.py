import json
import re
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import yaml
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)
from pacific_cli.policy.config import (
    PACIFIC_CLI_POLICY_API_VERSION,
    PACIFIC_CLI_POLICY_BACKSTOP_ATTACH_HINT,
    PACIFIC_CLI_POLICY_GRANT_ATTACH_HINT,
    PACIFIC_CLI_POLICY_SERVER_API,
)
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.types import (
    PacificCliAccessKind,
    PacificCliApiCallRecord,
    PacificCliCallInternalTools,
    PacificCliCallOutcome,
    PacificCliCallPage,
    PacificCliCallQuery,
    PacificCliDocumentAction,
    PacificCliEffectiveAccess,
    PacificCliOtherCallRecord,
    PacificCliPolicyKind,
    PacificCliPolicyName,
    PacificCliPolicyObject,
    PacificCliPrincipalId,
    PacificCliPrincipalKind,
    PacificCliPrincipalRef,
)

BASE = "http://pacific.test"
POLICY: dict[str, JsonValue] = {
    "api_version": "policy.pacific.app/v1alpha1",
    "kind": "PermissionPolicy",
    "metadata": {"name": "board-readers", "description": "Board decks"},
    "spec": {
        "role": "grant",
        "mode": "allowlist",
        "statements": [
            {
                "sid": "BoardDecks",
                "effect": "allow",
                "actions": ["document:Read", "document:Search"],
                "resources": ["*"],
                "when": [
                    {
                        "attr": "resource.metadata.labels",
                        "op": "contains",
                        "value": "board",
                    }
                ],
            }
        ],
    },
}
COVERAGE = {
    "surfaces": ["tool_calls"],
    "document_statements_enforced": False,
    "activation_condition": "active_attached_policy_and_organization_enforce",
}


def _principal(number: int, name: str, email: str) -> dict[str, JsonValue]:
    pacific_id = f"0190a1b2-0000-7000-8000-00000000000{number}"
    return {
        "enforcement_scope": COVERAGE,
        "kind": "user",
        "id": pacific_id,
        "prn": f"prn:user:{pacific_id}",
        "name": name,
        "email": email,
    }


ME = "0190a1b2-0000-7000-8000-000000000009"
ALICE = _principal(1, "Alice", "alice@acme.com")
ALICIA = _principal(2, "Alicia", "alicia@acme.com")
ADMIN = _principal(3, "Ada", "ada@acme.com")
#: The server's published examples of each route, as ``docs/api/snippets`` records them.
RECORDED = Path(__file__).parent / "recorded"


def recorded_replies(operation: str) -> dict[tuple[str, ...], httpx.Response]:
    """Each recorded answer of ``operation``, by its path parameters in order."""
    snippet = json.loads((RECORDED / f"{operation}.json").read_text(encoding="utf-8"))
    return {
        tuple(example["request"]["path_params"].values()): httpx.Response(
            example["response"]["status"], json=example["response"]["json"]
        )
        for example in snippet["examples"]
    }


def recorded_query_replies(
    operation: str,
) -> dict[frozenset[tuple[str, str]], httpx.Response]:
    """Each recorded answer of ``operation``, by its query."""
    snippet = json.loads((RECORDED / f"{operation}.json").read_text(encoding="utf-8"))
    return {
        frozenset(example["request"]["query"].items()): httpx.Response(
            example["response"]["status"], json=example["response"]["json"]
        )
        for example in snippet["examples"]
    }


EFFECTIVE_ACCESS = recorded_replies("policy_get_effective_access")
CALLS = recorded_query_replies("policy_list_calls")
NO_CALLS = httpx.Response(200, json={"items": [], "next_cursor": None})


GRANT: dict[str, JsonValue] = {
    "api_version": "policy.pacific.app/v1alpha1",
    "kind": "PermissionPolicy",
    "metadata": {"name": "sales-crm", "description": "Read and update Salesforce"},
    "spec": {
        "role": "grant",
        "mode": "allowlist",
        "statements": [
            {
                "sid": "ReadAndUpdateSalesforce",
                "actions": ["tool:Read", "tool:Write"],
                "resources": ["prn:tool:salesforce/*"],
                "require": {"step": "admin_approval", "ttl_seconds": 600},
                "except": ["prn:group:contractors"],
            }
        ],
    },
}
BACKSTOP: dict[str, JsonValue] = {
    "api_version": "policy.pacific.app/v1alpha1",
    "kind": "PermissionPolicy",
    "metadata": {"name": "salesforce-guardrails", "description": "Guardrails"},
    "spec": {
        "role": "backstop",
        "mode": "denylist",
        "statements": [
            {
                "sid": "NoDeletesOutsideRevOps",
                "effect": "deny",
                "actions": ["tool:Destructive"],
                "resources": ["prn:tool:salesforce/*"],
                "except": ["prn:group:revops"],
                "exemptable": False,
            }
        ],
    },
}
PRINCIPAL_SET: dict[str, JsonValue] = {
    "api_version": "policy.pacific.app/v1alpha1",
    "kind": "PrincipalSet",
    "metadata": {"name": "sales-team"},
    "spec": {
        "entries": ["prn:user:dana@acme.com", "prn:agent:deal-bot"],
    },
}
#: The routes the fake keeps every written object of, as the server stores them.
SAVED_KINDS = frozenset({"principal-sets", "detectors"})


def _stale(latest: int | None) -> httpx.Response:
    """The server's refusal of a write whose metadata.version is not the latest."""
    return httpx.Response(
        409,
        json={
            "error": "version_conflict",
            "message": "Someone wrote a newer version",
            "latest": latest,
        },
    )


class FakePolicyApi:
    """The policy routes as the server shapes them: a version per object, the stale-version refusal, principals and attachments."""

    def __init__(self) -> None:
        self.versions: dict[str, int] = {}
        self.writes: list[httpx.Request] = []
        self.reads: list[httpx.Request] = []
        self.policy_api_on = True
        self.simulations: list[dict[str, JsonValue]] = []
        self.caller_is_admin = True
        #: A member calling, not an administrator: the search matches names only.
        self.member: dict[str, JsonValue] | None = None
        #: The kind routes this server has; None for every kind the CLI names.
        self.kinds_served: frozenset[str] | None = None
        #: Each permission policy as written, by name; versions are in ``versions``.
        self.documents: dict[str, dict[str, JsonValue]] = {}
        #: Each saved object of a kind ``SAVED_KINDS`` names, by route and name.
        self.saved: dict[tuple[str, str], dict[str, JsonValue]] = {}
        #: Each attach or detach: its method, path and ``kind`` query.
        self.attachments: list[tuple[str, str, str | None]] = []
        #: Each attach and detach answers not_found, as for a policy with no such name.
        self.attach_missing = False
        #: The warnings an attach answers with.
        self.attach_warnings: list[dict[str, JsonValue]] = []
        #: The X-Request-Id each answer carries, in order: ``req-1``, ``req-2``, ...
        self.request_ids: list[str] = []
        #: The change history: one row per permission-policy write, newest first.
        self.changes: list[dict[str, JsonValue]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Each answer carries an ``X-Request-Id``, as the server's middleware sets one."""
        request_id = f"req-{len(self.request_ids) + 1}"
        self.request_ids.append(request_id)
        response = self._handle(request, request_id=request_id)
        response.headers["X-Request-Id"] = request_id
        return response

    def _handle(self, request: httpx.Request, *, request_id: str) -> httpx.Response:
        if not self.policy_api_on:
            return httpx.Response(404, json={"detail": "Not Found"})
        path = request.url.path.removeprefix("/public/v1/policy")
        if path == "/simulate" and request.method == "POST":
            return self._simulate(json.loads(request.content))
        if path == "/principals/user" and request.method == "GET":
            query = request.url.params.get("q", "").lower()
            items = [
                p
                for p in (ALICE, ALICIA)
                if query
                in (
                    str(p["name"]) if self.member else f"{p['name']} {p['email']}"
                ).lower()
            ]
            return httpx.Response(200, json={"items": items, "next_cursor": None})
        if path == "/principals/me":
            return httpx.Response(
                200,
                json={
                    "principal": self.member or ADMIN,
                    "is_admin": self.member is None,
                    "groups": [],
                    "policies": {"items": []},
                },
            )
        if path == "/changes":
            return httpx.Response(
                200, json={"items": self.changes, "next_cursor": None}
            )
        if path.endswith("/versions") and request.method == "GET":
            name = path.split("/")[2]
            if name not in self.versions:
                return httpx.Response(
                    404, json={"error": "not_found", "message": "No such object"}
                )
            items = [
                {
                    "version": version,
                    "active": version == self.versions[name],
                    "widening": "widening" if version == 1 else "narrowing",
                    "by": str(ADMIN["email"]),
                    "via": "api",
                    "at": "2026-12-27T10:00:00Z",
                    "change_note": None,
                }
                for version in range(self.versions[name], 0, -1)
            ]
            return httpx.Response(200, json={"items": items})
        if path == "/calls":
            self.reads.append(request)
            return CALLS.get(frozenset(request.url.params.items()), NO_CALLS)
        if path.endswith("/effective-access"):
            self.reads.append(request)
            _, _, kind, principal, _ = path.split("/")
            return EFFECTIVE_ACCESS[(kind, principal)]
        if path.startswith("/principals/"):
            _, _, kind, principal, _, policy = path.split("/")
            if self._role(policy) == "backstop":
                return httpx.Response(
                    422,
                    json={
                        "error": "wrong_target_kind",
                        "message": f"{policy} is a backstop; a grant attaches to "
                        "a user, group, agent identity, service or PrincipalSet",
                    },
                )
            return self._attached(
                request,
                policy=policy,
                target=f"prn:{kind.replace('_', '-')}:{principal}",
            )
        if path.startswith("/backstops/"):
            _, _, target, _, policy = path.split("/")
            if self._role(policy) == "grant":
                return httpx.Response(
                    422,
                    json={
                        "error": "wrong_target_kind",
                        "message": f"{policy} is a grant; a backstop attaches to "
                        "the organization or a connector",
                    },
                )
            return self._attached(request, policy=policy, target=target)
        segment, _, name = path.removeprefix("/").partition("/")
        if self.kinds_served is not None and segment not in self.kinds_served:
            # FastAPI's answer to a path value outside the route's enum.
            return httpx.Response(
                422,
                headers={"X-Request-Id": "req-kind"},
                json={
                    "detail": [
                        {
                            "type": "enum",
                            "loc": ["path", "kind"],
                            "msg": "Input should be 'permission-policies' or 'agents'",
                        }
                    ]
                },
            )
        if segment in SAVED_KINDS:
            return self._saved_kind(request, segment=segment, name=name)
        if request.method == "GET" and not name:
            items = [self._stored(stored) for stored in self.versions]
            return httpx.Response(200, json={"items": items, "next_cursor": None})
        if request.method == "GET":
            if name not in self.versions:
                return httpx.Response(
                    404, json={"error": "not_found", "message": "No such object"}
                )
            return httpx.Response(200, json=self._stored(name))
        if request.method == "PUT":
            return self._put(request, name=name, request_id=request_id)
        if request.method == "DELETE" and name not in self.versions:
            return httpx.Response(
                404, json={"error": "not_found", "message": "No such object"}
            )
        if request.method == "DELETE":
            del self.versions[name]
            gone = self.documents.pop(name, POLICY)
            return httpx.Response(
                200, json={"kind": gone["kind"], "name": name, "deleted": True}
            )
        return httpx.Response(405)

    def _role(self, policy: str) -> str | None:
        """A saved permission policy's ``spec.role``; None for a name never written."""
        document = self.documents.get(policy)
        if document is None:
            return None
        spec = document["spec"]
        assert isinstance(spec, dict)
        role = spec.get("role")
        return role if isinstance(role, str) else None

    def _attached(
        self, request: httpx.Request, *, policy: str, target: str
    ) -> httpx.Response:
        """An attach's view, or a detach's answer; each is recorded."""
        if self.attach_missing:
            return httpx.Response(
                404, json={"error": "not_found", "message": f"No policy {policy}"}
            )
        self.attachments.append(
            (request.method, request.url.path, request.url.params.get("kind"))
        )
        answer: dict[str, JsonValue] = {
            "policy": f"prn:policy:{policy}",
            "target": target,
        }
        if request.method == "PUT":
            answer |= {
                "enforcement_scope": COVERAGE,
                "enforced": False,
                "attached_at": "2026-11-25T00:00:00Z",
                "warnings": list(self.attach_warnings),
            }
        return httpx.Response(200, json=answer)

    def _saved_kind(
        self, request: httpx.Request, *, segment: str, name: str
    ) -> httpx.Response:
        """List, read, write and delete objects of one of ``SAVED_KINDS``."""
        key = (segment, name)
        if request.method == "GET" and not name:
            items = [doc for (kind, _), doc in self.saved.items() if kind == segment]
            return httpx.Response(200, json={"items": items, "next_cursor": None})
        if request.method == "PUT":
            self.writes.append(request)
            sent = json.loads(request.content)
            latest = self.saved[key]["metadata"]["version"] if key in self.saved else 0
            if sent["metadata"].get("version") != (latest or None):
                return _stale(latest or None)
            self.saved[key] = {
                **sent,
                "metadata": {**sent["metadata"], "version": latest + 1},
                "status": {"active": True},
                "enforcement_scope": COVERAGE,
                "statement_enforcement": [],
            }
            return httpx.Response(200 if latest else 201, json=self.saved[key])
        if key not in self.saved:
            return httpx.Response(
                404, json={"error": "not_found", "message": "No such object"}
            )
        if request.method == "DELETE":
            gone = self.saved.pop(key)
            return httpx.Response(
                200, json={"kind": gone["kind"], "name": name, "deleted": True}
            )
        return httpx.Response(200, json=self.saved[key])

    def _put(
        self, request: httpx.Request, *, name: str, request_id: str
    ) -> httpx.Response:
        self.writes.append(request)
        sent = json.loads(request.content)
        latest = self.versions.get(name)
        if sent["metadata"].get("version") != latest:
            return _stale(latest)
        if (
            sent["kind"] == "Agent"
            and latest is None
            and request.url.params.get("accepts_mcp_tos") != "true"
        ):
            # As the server does: a new agent needs the caller's acceptance.
            return httpx.Response(
                422,
                json={
                    "error": "validation_failed",
                    "message": "The object is invalid",
                    "errors": [
                        {
                            "path": "/",
                            "code": "mcp_tos_not_accepted",
                            "message": "Creating an agent accepts the Pacific MCP terms",
                            "suggestions": [],
                        }
                    ],
                },
            )
        if request.url.params.get("dry_run") == "true":
            # PolicyDryRunResponse: the verdict, and nothing written.
            return httpx.Response(
                200,
                json={
                    "valid": True,
                    "errors": [],
                    "warnings": [],
                    "normalized": sent,
                    "diff": [],
                    "widening": "narrowing",
                },
            )
        if sent["kind"] == "Agent":
            self.versions[name] = (latest or 0) + 1
            return httpx.Response(201, json={**sent, "status": {"active": True}})
        if sent["spec"]["statements"][0]["actions"] == ["document:Teleport"]:
            return httpx.Response(
                422,
                json={
                    "error": "validation_failed",
                    "message": "The object is invalid",
                    "errors": [
                        {
                            "path": "/spec/statements/0/actions/0",
                            "code": "unknown_action",
                            "message": "Unknown action",
                            "suggestions": ["document:Read"],
                        }
                    ],
                },
            )
        self.versions[name] = (latest or 0) + 1
        self.documents[name] = sent
        self.changes.insert(
            0,
            {
                "change_id": f"0190a1b2-0000-7000-8000-{len(self.changes):012d}",
                "change": "version_written",
                "kind": sent["kind"],
                "name": name,
                "version": self.versions[name],
                "by": ADMIN["email"],
                "via": "api",
                "at": "2026-12-27T10:00:00Z",
                "request_id": request_id,
                "self_approved": False,
                "diff": [],
            },
        )
        return httpx.Response(201 if latest is None else 200, json=self._stored(name))

    def _simulate(self, body: dict[str, JsonValue]) -> httpx.Response:
        """Four uploads, all allowed by the active policy; a candidate denies the last two."""
        self.simulations.append(body)
        if not self.caller_is_admin:
            return httpx.Response(
                403,
                json={
                    "error": "forbidden",
                    "message": "This needs a current organization administrator",
                },
            )
        stored = [f"prn:document:uploads/d{number}" for number in range(1, 5)]
        named = body.get("document_prns")
        asked = named if isinstance(named, list) else stored
        candidates = isinstance(body.get("candidate_policies"), list)
        active = {"allowed": True, "statements": ["board-readers/BoardDecks"]}
        denied = {"allowed": False, "statements": ["restrict/NoRestricted"]}
        documents: list[JsonValue] = []
        allowed = 0
        for prn in stored:
            if prn not in asked:
                continue
            restricted = candidates and prn in stored[2:]
            allowed += 0 if restricted else 1
            documents.append(
                {
                    "prn": prn,
                    "active": active,
                    "with_candidates": (denied if restricted else active)
                    if candidates
                    else None,
                }
            )
        return httpx.Response(
            200,
            json={
                "mode": "document",
                "as_user_id": body.get("as_user_id") or ME,
                "action": body.get("action", "document:Read"),
                "policy_revision": 12,
                "evaluated": len(documents),
                "allowed": allowed,
                "denied": len(documents) - allowed,
                "documents": documents,
                "skipped_prns": [prn for prn in asked if prn not in stored],
            },
        )

    def _stored(self, name: str) -> dict[str, JsonValue]:
        written = self.documents.get(name, POLICY)
        written_metadata = written["metadata"]
        assert isinstance(written_metadata, dict)
        metadata = {
            "name": name,
            "description": written_metadata.get("description", "Board decks"),
            "version": self.versions[name],
        }
        return {
            **written,
            "metadata": metadata,
            "status": written.get("status", {"active": True}),
            "enforcement_scope": COVERAGE,
            "statement_enforcement": [],
        }


@pytest.fixture
def api() -> FakePolicyApi:
    return FakePolicyApi()


@pytest.fixture
def policies(api: FakePolicyApi, tmp_path: Path) -> PacificCliPolicyService:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(api.handle))
    return PacificCliPolicyService(
        PacificCliApiClient(
            PacificCliResolvedProfile(
                name=None,
                source=PacificCliProfileSource.ENVIRONMENT_ONLY,
                base_url=BASE,
                credential=PacificCliApiKeyCredential(
                    api_key=SecretStr("sk_live_admin")
                ),
                credential_from_environment=True,
            ),
            http=http,
            profiles=PacificCliProfileService(
                settings,
                environment=PacificCliEnvironment(
                    profile=None, api_key=None, base_url=None
                ),
            ),
            oauth=PacificCliOAuthService(http, settings=settings),
            settings=settings,
        )
    )


def test_a_policy_file_reads_as_json_or_yaml(tmp_path: Path) -> None:
    (tmp_path / "p.json").write_text(json.dumps(POLICY), encoding="utf-8")
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(POLICY), encoding="utf-8")

    from_json = PacificCliPolicyService.read_document(tmp_path / "p.json")
    from_yaml = PacificCliPolicyService.read_document(tmp_path / "p.yaml")

    assert from_json == from_yaml
    assert from_json.metadata.name == "board-readers"
    assert from_json.kind.route is PacificCliPolicyKind.PERMISSION_POLICIES


def test_a_kind_reads_in_any_case_as_the_server_does(tmp_path: Path) -> None:
    (tmp_path / "p.json").write_text(
        json.dumps({**POLICY, "kind": "permissionpolicy"}), encoding="utf-8"
    )

    assert PacificCliPolicyService.read_document(tmp_path / "p.json").kind.route is (
        PacificCliPolicyKind.PERMISSION_POLICIES
    )


def test_a_file_that_is_not_a_policy_is_refused_before_sending(tmp_path: Path) -> None:
    (tmp_path / "p.json").write_text(
        json.dumps({**POLICY, "kind": "Spaceship"}), encoding="utf-8"
    )

    with pytest.raises(PacificCliError, match="is a Spaceship, which the server API"):
        PacificCliPolicyService.read_document(tmp_path / "p.json")
    (tmp_path / "p.json").write_text(json.dumps({"kind": 7}), encoding="utf-8")
    with pytest.raises(PacificCliError, match="is not a policy object"):
        PacificCliPolicyService.read_document(tmp_path / "p.json")


def test_apply_sends_the_file_as_written_to_its_kinds_route(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    written = policies.apply(
        PacificCliPolicyObject.model_validate(POLICY),
        activate=True,
        dry_run=False,
        overwrite=False,
        accepts_mcp_tos=False,
    )

    assert isinstance(written.body, dict)
    assert written.body["metadata"] == {
        "name": "board-readers",
        "description": "Board decks",
        "version": 1,
    }
    (write,) = api.writes
    assert write.url.path == "/public/v1/policy/permission-policies/board-readers"
    assert dict(write.url.params) == {"activate": "true", "dry_run": "false"}
    assert json.loads(write.content) == POLICY, (
        "nothing the CLI does not know is dropped"
    )


def test_a_stale_write_explains_the_conflict_and_overwrite_writes_on_top(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.versions["board-readers"] = 3
    document = PacificCliPolicyObject.model_validate(POLICY)

    with pytest.raises(
        PacificCliApiError,
        match=r"(?s)409 version_conflict.*latest version is 3.*--overwrite",
    ):
        policies.apply(
            document,
            activate=True,
            dry_run=False,
            overwrite=False,
            accepts_mcp_tos=False,
        )

    written = policies.apply(
        document, activate=True, dry_run=False, overwrite=True, accepts_mcp_tos=False
    )
    assert isinstance(written.body, dict)
    assert json.loads(api.writes[-1].content)["metadata"]["version"] == 3
    assert api.versions["board-readers"] == 4


def test_a_validation_refusal_lists_each_issue_and_suggestion(
    policies: PacificCliPolicyService,
) -> None:
    broken = json.loads(json.dumps(POLICY))
    broken["spec"]["statements"][0]["actions"] = ["document:Teleport"]

    with pytest.raises(PacificCliApiError) as refused:
        policies.apply(
            PacificCliPolicyObject.model_validate(broken),
            activate=True,
            dry_run=False,
            overwrite=False,
            accepts_mcp_tos=False,
        )

    message = refused.value.message
    assert "422 validation_failed: The object is invalid" in message
    assert (
        "error at /spec/statements/0/actions/0: Unknown action [unknown_action]"
        in message
    )
    assert "try: document:Read" in message


AGENT: dict[str, JsonValue] = {
    "api_version": "policy.pacific.app/v1alpha1",
    "kind": "Agent",
    "metadata": {"name": "deal-brief-agent"},
    "spec": {"acts_as": "user:alice@acme.com"},
}


def test_creating_an_agent_without_accepting_the_terms_says_how_to_accept(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        policies.apply(
            PacificCliPolicyObject.model_validate(AGENT),
            activate=True,
            dry_run=False,
            overwrite=False,
            accepts_mcp_tos=False,
        )

    assert "[mcp_tos_not_accepted]" in refused.value.message
    assert "--accept-mcp-terms" in refused.value.message
    (write,) = api.writes
    assert "accepts_mcp_tos" not in write.url.params, "never accepted silently"


def test_accepting_the_terms_creates_the_agent(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    created = policies.apply(
        PacificCliPolicyObject.model_validate(AGENT),
        activate=True,
        dry_run=False,
        overwrite=False,
        accepts_mcp_tos=True,
    )

    assert isinstance(created.body, dict)
    assert created.body["kind"] == "Agent"
    (write,) = api.writes
    assert write.url.path == "/public/v1/policy/agents/deal-brief-agent"
    assert write.url.params["accepts_mcp_tos"] == "true"


@pytest.mark.parametrize(
    ("document", "route"),
    [
        (GRANT, "permission-policies"),
        (BACKSTOP, "permission-policies"),
        (PRINCIPAL_SET, "principal-sets"),
    ],
    ids=["grant", "backstop", "PrincipalSet"],
)
def test_each_kind_is_applied_listed_read_and_deleted_on_its_route(
    policies: PacificCliPolicyService,
    api: FakePolicyApi,
    tmp_path: Path,
    document: dict[str, JsonValue],
    route: str,
) -> None:
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    read = policies.read_document(tmp_path / "p.yaml")
    kind = PacificCliPolicyKind(route)
    name = PacificCliPolicyName(read.metadata.name)

    policies.apply(
        read, activate=True, dry_run=False, overwrite=False, accepts_mcp_tos=False
    )

    (write,) = api.writes
    assert write.url.path == f"/public/v1/policy/{route}/{name}"
    assert json.loads(write.content) == document, "sent as written"
    assert [item.metadata.name for item in policies.objects(kind)] == [name]
    fetched = policies.object(kind, name=name)
    assert (fetched.kind.value, fetched.metadata.version) == (document["kind"], 1)
    assert (
        fetched.model_dump(mode="json", exclude_none=True)["spec"] == (document["spec"])
    )
    deleted = policies.delete(kind, name=name).parsed
    assert (deleted.kind, deleted.name) == (document["kind"], name)
    assert list(policies.objects(kind)) == []


def test_overwrite_writes_a_grant_on_top_of_its_latest_version(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    grant = PacificCliPolicyObject.model_validate(GRANT)
    policies.apply(
        grant, activate=True, dry_run=False, overwrite=False, accepts_mcp_tos=False
    )

    with pytest.raises(PacificCliApiError, match="409 version_conflict"):
        policies.apply(
            grant, activate=True, dry_run=False, overwrite=False, accepts_mcp_tos=False
        )
    policies.apply(
        grant, activate=False, dry_run=False, overwrite=True, accepts_mcp_tos=False
    )

    assert json.loads(api.writes[-1].content)["metadata"]["version"] == 1
    assert api.writes[-1].url.params["activate"] == "false"
    assert api.versions["sales-crm"] == 2


def test_a_principal_set_is_read_whole_with_what_its_status_says(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.saved[("principal-sets", "sales-team")] = {
        **PRINCIPAL_SET,
        "metadata": {"name": "sales-team", "version": 3},
        "status": {"unresolved_entries": ["prn:user:dana@acme.com"]},
        "enforcement_scope": COVERAGE,
        "statement_enforcement": [],
    }

    fetched = policies.object(
        PacificCliPolicyKind.PRINCIPAL_SETS, name=PacificCliPolicyName("sales-team")
    )

    assert fetched.status is not None and fetched.status.active is None
    assert fetched.model_dump(mode="json", exclude_none=True)["status"] == {
        "unresolved_entries": ["prn:user:dana@acme.com"]
    }, "a status field the CLI does not name is still printed"


@pytest.mark.parametrize("kind", ["GrantPolicy", "DenyPolicy"])
def test_a_kind_the_pinned_server_api_lacks_is_refused_before_sending(
    tmp_path: Path, kind: str
) -> None:
    """The GrantPolicy/DenyPolicy split is a later server's: refused here, not sent."""
    (tmp_path / "p.yaml").write_text(
        yaml.safe_dump({**GRANT, "kind": kind}), encoding="utf-8"
    )

    with pytest.raises(PacificCliError) as refused:
        PacificCliPolicyService.read_document(tmp_path / "p.yaml")

    message = refused.value.message
    assert f"is a {kind}, which the server API this CLI calls does not have" in message
    assert PACIFIC_CLI_POLICY_SERVER_API in message
    assert PACIFIC_CLI_POLICY_API_VERSION in message
    assert "PermissionPolicy" in message


def test_a_server_that_lacks_a_kind_route_is_named_against_the_pinned_api(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    """An older or newer server answers a kind it lacks with FastAPI's 422 on the path."""
    api.kinds_served = frozenset({"permission-policies", "agents"})

    with pytest.raises(PacificCliApiError) as refused:
        list(policies.objects(PacificCliPolicyKind.PRINCIPAL_SETS))

    message = refused.value.format_message()
    assert "The server does not take this policy kind" in message
    assert PACIFIC_CLI_POLICY_SERVER_API in message
    assert re.search(r"\nrequest id: req-\d+$", message)


def test_a_name_missing_under_one_kind_says_how_to_look_under_another(
    policies: PacificCliPolicyService,
) -> None:
    for call in (policies.object, policies.delete):
        with pytest.raises(PacificCliApiError) as missing:
            call(
                PacificCliPolicyKind.PERMISSION_POLICIES,
                name=PacificCliPolicyName("board-readers"),
            )

        assert missing.value.status_code == 404
        assert "No permission-policies object has that name" in missing.value.message
        assert "pass --kind" in missing.value.message


def test_a_status_read_back_from_the_server_is_not_sent_on_write_or_simulate(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    read = PacificCliPolicyObject.model_validate(
        {**PRINCIPAL_SET, "status": {"unresolved_entries": ["prn:user:gone"]}}
    )

    policies.apply(
        read, activate=True, dry_run=False, overwrite=False, accepts_mcp_tos=False
    )

    policies.simulate(
        as_user=None,
        action=PacificCliDocumentAction.SEARCH,
        candidates=[read],
        document_prns=(),
        limit=None,
    )

    assert "status" not in json.loads(api.writes[0].content)
    assert api.simulations[0]["candidate_policies"] == [PRINCIPAL_SET]


def test_a_principal_set_is_named_by_its_name(
    policies: PacificCliPolicyService,
) -> None:
    principal = policies.principal_id(
        PacificCliPrincipalKind.PRINCIPAL_SET, reference="sales-team"
    )

    attached = policies.attach(
        PacificCliPolicyName("sales-crm"),
        kind=PacificCliPolicyKind.PERMISSION_POLICIES,
        principal=PacificCliPrincipalRef(
            kind=PacificCliPrincipalKind.PRINCIPAL_SET, id=principal
        ),
    ).parsed

    assert principal == "sales-team"
    assert attached.target == "prn:principal-set:sales-team"


def test_listing_reads_the_servers_objects(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.versions["board-readers"] = 2

    fetched = policies.object(
        PacificCliPolicyKind.PERMISSION_POLICIES,
        name=PacificCliPolicyName("board-readers"),
    )

    assert fetched.metadata.version == 2
    assert fetched.status is not None and fetched.status.active


def test_a_user_is_named_by_id_or_by_exact_email(
    policies: PacificCliPolicyService,
) -> None:
    by_id = policies.principal_id(
        PacificCliPrincipalKind.USER, reference=str(ALICE["id"])
    )
    by_email = policies.principal_id(
        PacificCliPrincipalKind.USER, reference="Alice@Acme.com"
    )

    assert by_id == by_email == ALICE["id"]
    assert UUID(by_id)


def test_a_name_that_matches_nobody_exactly_is_not_guessed(
    policies: PacificCliPolicyService,
) -> None:
    with pytest.raises(PacificCliError, match="no user matches 'ali' exactly"):
        policies.principal_id(PacificCliPrincipalKind.USER, reference="ali")


def test_an_agent_is_named_by_its_agent_id(policies: PacificCliPolicyService) -> None:
    assert (
        policies.principal_id(PacificCliPrincipalKind.AGENT, reference="deal-bot")
        == "deal-bot"
    )


def test_attach_targets_the_principal(policies: PacificCliPolicyService) -> None:
    attached = policies.attach(
        PacificCliPolicyName("board-readers"),
        kind=PacificCliPolicyKind.PERMISSION_POLICIES,
        principal=PacificCliPrincipalRef(
            kind=PacificCliPrincipalKind.USER,
            id=PacificCliPrincipalId(str(ALICE["id"])),
        ),
    ).parsed

    assert attached.policy == "prn:policy:board-readers"
    assert attached.target == ALICE["prn"]
    assert not attached.enforcement_scope.document_statements_enforced


#: Each principal kind and the id the routes take.
PRINCIPALS = [
    (PacificCliPrincipalKind.USER, str(ALICE["id"])),
    (PacificCliPrincipalKind.GROUP, "g-1"),
    (PacificCliPrincipalKind.AGENT, "deal-bot"),
    (PacificCliPrincipalKind.SERVICE, "billing"),
    (PacificCliPrincipalKind.PRINCIPAL_SET, "sales-team"),
]


@pytest.mark.parametrize(("kind", "ident"), PRINCIPALS)
@pytest.mark.parametrize("detach", [False, True])
def test_a_principal_takes_the_principals_route(
    policies: PacificCliPolicyService,
    api: FakePolicyApi,
    kind: PacificCliPrincipalKind,
    ident: str,
    detach: bool,
) -> None:
    call = policies.detach if detach else policies.attach

    call(
        PacificCliPolicyName("p"),
        kind=PacificCliPolicyKind.PERMISSION_POLICIES,
        principal=PacificCliPrincipalRef(kind=kind, id=PacificCliPrincipalId(ident)),
    )

    assert api.attachments == [
        (
            "DELETE" if detach else "PUT",
            f"/public/v1/policy/principals/{kind.value}/{ident}/policies/p",
            None,
        )
    ]


@pytest.mark.parametrize("detach", [False, True])
def test_the_organization_takes_the_backstop_route_with_the_policys_kind(
    policies: PacificCliPolicyService, api: FakePolicyApi, detach: bool
) -> None:
    call = policies.detach if detach else policies.attach

    done = call(
        PacificCliPolicyName("default-access"),
        kind=PacificCliPolicyKind.PERMISSION_POLICIES,
        principal=None,
    )

    assert done.parsed.target == "organization"
    assert api.attachments == [
        (
            "DELETE" if detach else "PUT",
            "/public/v1/policy/backstops/organization/policies/default-access",
            "PermissionPolicy",
        )
    ]


def test_a_backstop_sent_to_a_principal_shows_the_servers_refusal(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.versions["block-exports"] = 1
    api.documents["block-exports"] = BACKSTOP

    with pytest.raises(PacificCliApiError) as refused:
        policies.attach(
            PacificCliPolicyName("block-exports"),
            kind=PacificCliPolicyKind.PERMISSION_POLICIES,
            principal=PacificCliPrincipalRef(
                kind=PacificCliPrincipalKind.AGENT,
                id=PacificCliPrincipalId("deal-bot"),
            ),
        )

    assert str(refused.value).splitlines() == [
        "422 wrong_target_kind: block-exports is a backstop; a grant attaches "
        "to a user, group, agent identity, service or PrincipalSet",
        f"  {PACIFIC_CLI_POLICY_BACKSTOP_ATTACH_HINT}",
    ]


def test_a_grant_sent_to_the_organization_shows_the_servers_refusal(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.versions["sales-crm"] = 1
    api.documents["sales-crm"] = GRANT

    with pytest.raises(PacificCliApiError) as refused:
        policies.attach(
            PacificCliPolicyName("sales-crm"),
            kind=PacificCliPolicyKind.PERMISSION_POLICIES,
            principal=None,
        )

    assert str(refused.value).splitlines() == [
        "422 wrong_target_kind: sales-crm is a grant; a backstop attaches to the "
        "organization or a connector",
        f"  {PACIFIC_CLI_POLICY_GRANT_ATTACH_HINT}",
    ]


def test_a_bare_404_says_the_policy_api_may_be_off(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.policy_api_on = False

    with pytest.raises(PacificCliApiError, match="access_policy_api_enabled"):
        list(policies.objects(PacificCliPolicyKind.PERMISSION_POLICIES))


RESTRICT: dict[str, JsonValue] = {
    **POLICY,
    "metadata": {"name": "restrict"},
    "spec": {
        "role": "grant",
        "mode": "allowlist",
        "statements": [
            {
                "sid": "NoRestricted",
                "effect": "deny",
                "actions": ["document:Search"],
                "resources": ["*"],
            }
        ],
    },
}


def test_simulate_judges_as_a_person_named_by_email_with_an_unsaved_policy(
    policies: PacificCliPolicyService, api: FakePolicyApi, tmp_path: Path
) -> None:
    (tmp_path / "restrict.yaml").write_text(yaml.safe_dump(RESTRICT), encoding="utf-8")

    simulation = policies.simulate(
        as_user="alice@acme.com",
        action=PacificCliDocumentAction.SEARCH,
        candidates=[policies.read_document(tmp_path / "restrict.yaml")],
        document_prns=(),
        limit=None,
    )

    (sent,) = api.simulations
    assert sent == {
        "mode": "document",
        "as_user_id": ALICE["id"],
        "action": "document:Search",
        "candidate_policies": [RESTRICT],
    }, "the candidate goes as written, and nothing unasked is sent"
    assert (simulation.evaluated, simulation.allowed) == (4, 2)
    assert simulation.allowed_under_active == 4
    assert str(simulation.as_user_id) == ALICE["id"]


def test_simulate_as_yourself_sends_only_the_mode_and_action(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    simulation = policies.simulate(
        as_user=None,
        action=PacificCliDocumentAction.READ,
        candidates=[],
        document_prns=(),
        limit=None,
    )

    assert api.simulations == [{"mode": "document", "action": "document:Read"}]
    assert str(simulation.as_user_id) == ME
    assert all(document.with_candidates is None for document in simulation.documents)


def test_named_documents_the_server_did_not_judge_come_back_as_skipped(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    simulation = policies.simulate(
        as_user=None,
        action=PacificCliDocumentAction.SEARCH,
        candidates=[],
        document_prns=["prn:document:uploads/d1", "prn:document:uploads/gone"],
        limit=3,
    )

    assert api.simulations[0]["document_prns"] == [
        "prn:document:uploads/d1",
        "prn:document:uploads/gone",
    ]
    assert api.simulations[0]["limit"] == 3
    assert [document.prn for document in simulation.documents] == [
        "prn:document:uploads/d1"
    ]
    assert simulation.skipped_prns == ["prn:document:uploads/gone"]


def test_simulating_as_someone_who_is_not_there_sends_nothing(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    with pytest.raises(PacificCliError, match="no user matches 'bob@acme.com'"):
        policies.simulate(
            as_user="bob@acme.com",
            action=PacificCliDocumentAction.SEARCH,
            candidates=[],
            document_prns=(),
            limit=None,
        )

    assert api.simulations == []


def test_a_member_is_refused_simulate_in_the_policy_apis_terms(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.caller_is_admin = False

    with pytest.raises(PacificCliApiError) as refused:
        policies.simulate(
            as_user=None,
            action=PacificCliDocumentAction.SEARCH,
            candidates=[],
            document_prns=(),
            limit=None,
        )

    assert refused.value.message == (
        "403 forbidden: This needs a current organization administrator"
    )


def test_effective_access_reads_an_agent_by_its_agent_id(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    access = PacificCliEffectiveAccess.model_validate(
        policies.effective_access(
            PacificCliAccessKind.AGENT,
            principal_id=PacificCliPrincipalId("research_bot"),
        )
    )

    (read,) = api.reads
    assert read.url.path == (
        "/public/v1/policy/principals/agent/research_bot/effective-access"
    )
    assert access.kind is PacificCliAccessKind.AGENT
    assert access.initiator_user_id == "0196f0a2-7c1e-7d3a-9a51-3b2f6c0e8d14"
    (drive,) = access.connectors
    declared = {tool.name: declares for declares, tool in drive.tools()}
    assert declared == {
        "list_files": "read",
        "read_file": "read",
        "create_file": "write",
        "delete_file": "destructive",
    }
    delete = drive.destructive[0]
    assert [(r.identity, r.outcome, r.statements) for r in delete.refused_by] == [
        ("agent", "not_granted", []),
        ("initiator", "deny", ["no-deletes/NoDeletes"]),
    ]


def test_effective_access_for_an_agent_you_may_not_act_as_is_a_404(
    policies: PacificCliPolicyService,
) -> None:
    with pytest.raises(PacificCliApiError, match="404 not_found: No such principal"):
        policies.effective_access(
            PacificCliAccessKind.AGENT,
            principal_id=PacificCliPrincipalId("finance_bot"),
        )


def test_calls_send_each_filter_by_the_routes_own_name(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    reply = policies.calls(
        PacificCliCallQuery(
            agent_id="clerk",
            tool="access-playground-drive__delete_file",
            outcome=PacificCliCallOutcome.BLOCKED,
            since="2026-11-25T10:00:00Z",
            internal_tools=PacificCliCallInternalTools.HIDDEN,
            limit=20,
            cursor="page-2",
        )
    )

    (read,) = api.reads
    assert read.url.path == "/public/v1/policy/calls"
    assert dict(read.url.params) == {
        "agent_id": "clerk",
        "tool": "access-playground-drive__delete_file",
        "outcome": "blocked",
        "since": "2026-11-25T10:00:00Z",
        "internal_tools": "hidden",
        "limit": "20",
        "cursor": "page-2",
    }
    assert reply == {"items": [], "next_cursor": None}


def test_calls_name_a_person_by_email(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    policies.calls(PacificCliCallQuery(user_id="alice@acme.com"))

    (read,) = api.reads
    assert dict(read.url.params) == {"user_id": str(ALICE["id"])}


def test_a_recorded_page_reads_api_calls_with_their_answer(
    policies: PacificCliPolicyService,
) -> None:
    reply = policies.calls(
        PacificCliCallQuery(
            user_id="0197c3a2-5c1e-7b11-9a4d-3f2b6c8d9e01",
            since="2026-11-25T10:00:00Z",
        )
    )

    allowed, refused = PacificCliCallPage.model_validate(reply).items
    assert isinstance(allowed, PacificCliApiCallRecord)
    assert isinstance(refused, PacificCliApiCallRecord)
    assert allowed.allowed_by == "own_access"
    assert refused.request.refusal_reason == "validation_failed"


def test_a_member_names_themselves_by_their_own_email(
    policies: PacificCliPolicyService, api: FakePolicyApi
) -> None:
    api.member = ALICE

    assert policies.principal_id(
        PacificCliPrincipalKind.USER, reference="Alice@acme.com"
    ) == PacificCliPrincipalId(str(ALICE["id"]))
    with pytest.raises(PacificCliError, match="no user matches"):
        policies.principal_id(PacificCliPrincipalKind.USER, reference="alicia@acme.com")


def test_a_call_of_a_kind_the_cli_does_not_know_still_reads() -> None:
    row = json.loads(CALLS[frozenset({("agent_id", "clerk")})].content)["items"][0]

    page = PacificCliCallPage.model_validate(
        {"items": [{**row, "kind": "approval"}], "next_cursor": None}
    )

    (other,) = page.items
    assert isinstance(other, PacificCliOtherCallRecord)
    assert (other.kind, other.outcome) == ("approval", "blocked")
