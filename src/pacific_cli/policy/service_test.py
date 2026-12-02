import json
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
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.types import (
    PacificCliDocumentAction,
    PacificCliPolicyKind,
    PacificCliPolicyName,
    PacificCliPolicyObject,
    PacificCliPrincipalId,
    PacificCliPrincipalKind,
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


class FakePolicyApi:
    """The policy routes as the server shapes them: a version per object, the stale-version refusal, principals and attachments."""

    def __init__(self) -> None:
        self.versions: dict[str, int] = {}
        self.writes: list[httpx.Request] = []
        self.policy_api_on = True
        self.simulations: list[dict[str, JsonValue]] = []
        self.caller_is_admin = True

    def handle(self, request: httpx.Request) -> httpx.Response:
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
                if query in f"{p['name']} {p['email']}".lower()
            ]
            return httpx.Response(200, json={"items": items, "next_cursor": None})
        if path.startswith("/principals/"):
            _, _, kind, principal, _, policy = path.split("/")
            return httpx.Response(
                200,
                json={
                    "enforcement_scope": COVERAGE,
                    "policy": f"prn:policy:{policy}",
                    "target": f"prn:{kind}:{principal}",
                    "enforced": False,
                    "target_kind": kind,
                    "attached_at": "2026-11-25T00:00:00Z",
                },
            )
        name = path.rsplit("/", 1)[1]
        if request.method == "GET":
            if name not in self.versions:
                return httpx.Response(
                    404, json={"error": "not_found", "message": "No such object"}
                )
            return httpx.Response(200, json=self._stored(name))
        if request.method == "PUT":
            return self._put(request, name=name)
        return httpx.Response(405)

    def _put(self, request: httpx.Request, *, name: str) -> httpx.Response:
        self.writes.append(request)
        sent = json.loads(request.content)
        latest = self.versions.get(name)
        if sent["metadata"].get("version") != latest:
            return httpx.Response(
                409,
                json={
                    "error": "version_conflict",
                    "message": "Someone wrote a newer version",
                    "latest": latest,
                },
            )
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
        metadata = {
            "name": name,
            "description": "Board decks",
            "version": self.versions[name],
        }
        return {
            **POLICY,
            "metadata": metadata,
            "status": {"active": True},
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

    assert isinstance(written, dict)
    assert written["metadata"] == {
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
    assert isinstance(written, dict)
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

    assert isinstance(created, dict)
    assert created["kind"] == "Agent"
    (write,) = api.writes
    assert write.url.path == "/public/v1/policy/agents/deal-brief-agent"
    assert write.url.params["accepts_mcp_tos"] == "true"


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
        PacificCliPrincipalKind.USER,
        principal_id=PacificCliPrincipalId(str(ALICE["id"])),
        policy=PacificCliPolicyName("board-readers"),
    )

    assert attached.policy == "prn:policy:board-readers"
    assert attached.target == ALICE["prn"]
    assert not attached.enforcement_scope.document_statements_enforced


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
