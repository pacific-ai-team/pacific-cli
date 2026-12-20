"""``pacific policy simulate``, ``policy enforcement``, ``access`` and ``calls``.

``simulate`` against a fake Policy API (what an administrator reads before
applying a change); ``access`` and ``calls`` against the server's recorded
replies; ``policy enforcement`` against the recorded access of the caller.
"""

import json
import re
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.policy.commands import access_command, activity_command, policy_group
from pacific_cli.policy.service_test import (
    CALLS,
    COVERAGE,
    EFFECTIVE_ACCESS,
    NO_CALLS,
    RESTRICT,
    FakePolicyApi,
)
from pacific_cli.policy.types import PacificCliPolicyKind

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakePolicyApi:
    return FakePolicyApi()


def _policy(tmp_path: Path, api: FakePolicyApi, *args: str) -> Result:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path / "config"),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("prod", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "prod", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_admin"))
    )
    return CliRunner().invoke(
        policy_group, list(args), obj=runtime, env={"COLUMNS": "200"}
    )


def test_a_candidate_shows_each_change_and_both_counts(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    restrict = tmp_path / "restrict.yaml"
    restrict.write_text(yaml.safe_dump(RESTRICT), encoding="utf-8")

    result = _policy(
        tmp_path,
        api,
        "simulate",
        "--as",
        "alice@acme.com",
        "--candidate",
        str(restrict),
    )

    assert result.exit_code == 0, result.output
    assert "document:Search  policy revision 12" in result.output
    assert "with candidates" in result.output
    rows = [line.split() for line in result.output.splitlines() if "uploads/" in line]
    assert [row[:3] for row in rows] == [
        ["prn:document:uploads/d1", "allowed", "allowed"],
        ["prn:document:uploads/d2", "allowed", "allowed"],
        ["prn:document:uploads/d3", "allowed", "denied"],
        ["prn:document:uploads/d4", "allowed", "denied"],
    ]
    assert rows[3][3] == "restrict/NoRestricted", "what denies it is named"
    assert (
        "2 of 4 allowed with the candidate policies (4 under the active policies alone)"
        in result.output
    )


def test_without_a_candidate_there_is_one_verdict_and_one_count(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _policy(tmp_path, api, "simulate", "--action", "document:Read")

    assert result.exit_code == 0, result.output
    assert "with candidates" not in result.output
    assert "4 of 4 allowed\n" in result.output
    assert api.simulations == [{"mode": "document", "action": "document:Read"}]


def test_named_documents_not_judged_are_listed(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _policy(
        tmp_path,
        api,
        "simulate",
        "--document",
        "prn:document:uploads/d2",
        "--document",
        "prn:document:uploads/gone",
    )

    assert result.exit_code == 0, result.output
    assert "1 of 1 allowed" in result.output
    assert "Not judged" in result.output and "uploads/gone" in result.output


def test_json_is_the_servers_answer(tmp_path: Path, api: FakePolicyApi) -> None:
    result = _policy(tmp_path, api, "simulate", "--json")

    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert (answer["evaluated"], answer["allowed"]) == (4, 4)
    assert answer["documents"][0]["prn"] == "prn:document:uploads/d1"


def test_an_action_the_server_does_not_define_is_refused_before_sending(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _policy(tmp_path, api, "simulate", "--action", "document:Teleport")

    assert result.exit_code == 2
    assert api.simulations == []


ME = "0196f0a2-7c1e-7d3a-9a51-3b2f6c0e8d14"


ADA = "0197c3a2-5c1e-7b11-9a4d-3f2b6c8d9e01"
CLERK = frozenset({("agent_id", "clerk")})
#: The cursor of a page with more after it.
NEXT = "b64-next-page"


def _replay(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/public/v1/policy/calls":
        query = frozenset(request.url.params.items())
        if ("cursor", NEXT) in query:
            return NO_CALLS
        if ("limit", "1") in query:
            first = json.loads(CALLS[CLERK].content)
            return httpx.Response(
                200, json={"items": first["items"][:1], "next_cursor": NEXT}
            )
        return CALLS[query]
    _, kind, principal, _ = request.url.path.rsplit("/", 3)
    return EFFECTIVE_ACCESS[(kind, principal)]


@pytest.fixture
def runtime(tmp_path: Path) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(_replay)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url="http://pacific.test", make_current=True)
    runtime.profiles.save_credential(
        "local", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_x"))
    )
    return runtime


def test_ls_shows_the_kill_switch_and_a_dash_for_a_kind_without_one(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    api.listed[PacificCliPolicyKind.PERMISSION_POLICIES] = [
        {
            "kind": "PermissionPolicy",
            "metadata": {"name": "on", "version": 1},
            "status": {"active": True},
        },
        {
            "kind": "PermissionPolicy",
            "metadata": {"name": "off", "version": 2},
            "status": {"active": False},
        },
    ]
    api.listed[PacificCliPolicyKind.DETECTORS] = [
        {"kind": "Detector", "metadata": {"name": "ssn", "version": 1}, "status": {}},
        {"kind": "Detector", "metadata": {"name": "iban", "version": 3}},
    ]

    policies = _policy(tmp_path, api, "ls")
    detectors = _policy(tmp_path, api, "ls", "--kind", "detectors")

    assert policies.exit_code == 0, policies.output
    assert detectors.exit_code == 0, detectors.output
    assert [line.split() for line in policies.output.splitlines()[1:]] == [
        ["on", "1", "yes"],
        ["off", "2", "no"],
    ]
    assert [line.split() for line in detectors.output.splitlines()[1:]] == [
        ["ssn", "1", "-"],
        ["iban", "3", "-"],
    ]


def test_access_lists_each_tool_with_its_decision_and_why(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(access_command, ["agent", "research_bot"], obj=runtime)

    assert result.exit_code == 0, result.output
    assert "agent research_bot, acting as user 0196f0a2-8a40" in result.output
    assert f"started by user {ME}" in result.output
    assert "policy revision: 12" in result.output
    assert "Access Playground Drive (access-playground-drive)" in result.output
    assert re.search(r"list_files\s+read\s+allowed", result.output), result.output
    assert re.search(
        r"delete_file\s+destructive\s+refused\s+agent: not_granted; initiator: deny\s+by",
        result.output,
    ), result.output
    assert "Not enforced" not in result.output


def test_access_names_held_steps_and_unconnected_connectors(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(access_command, ["user", ME], obj=runtime)

    assert result.exit_code == 0, result.output
    assert f"user {ME}" in result.output
    assert "GitHub (github, not connected)" in result.output
    assert re.search(
        r"create_issue\s+write\s+needs approval\s+needs admin_approval; user: held",
        result.output,
    ), result.output
    assert re.search(r"sync_repository\s+undeclared\s+not judged", result.output)


def test_access_json_is_the_servers_answer(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        access_command, ["agent", "research_bot", "--json"], obj=runtime
    )

    assert result.exit_code == 0, result.output
    expected = json.loads(EFFECTIVE_ACCESS[("agent", "research_bot")].content)
    assert json.loads(result.output) == expected


def test_access_to_an_agent_you_may_not_act_as_says_so(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(access_command, ["agent", "finance_bot"], obj=runtime)

    assert result.exit_code == 1
    assert "404 not_found: No such principal" in result.output


def test_calls_print_each_blocked_call_with_what_decided_it(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(
        activity_command,
        ["--agent-id", "clerk", "--outcome", "blocked"],
        obj=runtime,
    )

    assert result.exit_code == 0, result.output
    assert re.search(r"2026-11-25T10:02:00Z\s+blocked\s+agent clerk", result.output), (
        result.output
    )
    assert "BLOCKED_BY_POLICY agents-read-only/NoDeletes" in result.output
    assert "More:" not in result.output


def test_calls_say_what_allowed_a_call(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(activity_command, ["--agent-id", "clerk"], obj=runtime)

    assert result.exit_code == 0, result.output
    assert "ALLOWED by policy agents-read-only/DriveReads" in result.output


def test_calls_print_api_calls_with_their_answer(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        activity_command,
        ["--user-id", ADA, "--since", "2026-11-25T10:00:00Z"],
        obj=runtime,
    )

    assert result.exit_code == 0, result.output
    assert re.search(r"allowed\s+Ada Okafor\s+PUT", result.output), result.output
    assert "200 by own_access" in result.output
    assert "422 validation_failed The policy did not validate" in result.output


def test_calls_print_the_cursor_to_continue_and_take_it_back(
    runtime: PacificCliRuntime,
) -> None:
    first = CliRunner().invoke(
        activity_command, ["--agent-id", "clerk", "--limit", "1"], obj=runtime
    )
    rest = CliRunner().invoke(
        activity_command,
        ["--agent-id", "clerk", "--limit", "1", "--cursor", NEXT],
        obj=runtime,
    )

    assert first.exit_code == 0, first.output
    assert f"More: pass --cursor {NEXT}" in first.output
    assert rest.exit_code == 0, rest.output
    assert "No calls." in rest.output


def test_calls_json_is_the_servers_reply(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        activity_command, ["--agent-id", "clerk", "--json"], obj=runtime
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == json.loads(CALLS[CLERK].content)


def test_access_folds_long_names_and_prints_brackets_as_written(
    runtime: PacificCliRuntime,
) -> None:
    reply = json.loads(EFFECTIVE_ACCESS[("agent", "research_bot")].content)
    tool = reply["connectors"][0]["destructive"][0]
    tool["name"] = "delete_file_and_every_version_of_it_in_every_folder_[all]"
    long_access = httpx.Response(200, json=reply)
    runtime.http = httpx.Client(transport=httpx.MockTransport(lambda _: long_access))

    result = CliRunner().invoke(access_command, ["agent", "research_bot"], obj=runtime)

    assert result.exit_code == 0, result.output
    assert "…" not in result.output
    assert "_[a" in result.output and "ll]" in result.output


def test_calls_print_a_row_of_an_unknown_kind_by_its_common_fields(
    runtime: PacificCliRuntime,
) -> None:
    row = json.loads(CALLS[CLERK].content)["items"][0]
    page = httpx.Response(
        200, json={"items": [{**row, "kind": "approval"}], "next_cursor": None}
    )
    runtime.http = httpx.Client(transport=httpx.MockTransport(lambda _: page))

    result = CliRunner().invoke(activity_command, [], obj=runtime)

    assert result.exit_code == 0, result.output
    assert "blocked  agent clerk  (approval)" in result.output


class _Organization:
    """The two routes ``policy enforcement`` reads, for one organization's modes."""

    def __init__(self, *, tool_calls: bool, documents: bool | None) -> None:
        self.asked: list[str] = []
        self._access = json.loads(EFFECTIVE_ACCESS[("user", ME)].content) | {
            "enforced": tool_calls
        }
        #: The server works the coverage out on the caller's record itself, and
        #: leaves the copy inside ``policies`` at its default.
        self._me: dict[str, object] = {
            "policies": {"items": [], "enforcement_scope": COVERAGE}
        }
        if documents is not None:
            self._me["enforcement_scope"] = COVERAGE | {
                "surfaces": ["tool_calls", *(["documents"] if documents else [])],
                "document_statements_enforced": documents,
            }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if request.url.path == "/public/v1/policy/principals/me":
            return httpx.Response(
                200,
                json={
                    "principal": {
                        "kind": "user",
                        "id": ME,
                        "prn": f"prn:user:{ME}",
                        "name": "Ada",
                        "email": "ada@acme.com",
                    },
                    "is_admin": True,
                    "groups": [],
                    **self._me,
                },
            )
        if request.url.path.endswith("/effective-access"):
            return httpx.Response(200, json=self._access)
        return httpx.Response(404, json={"detail": "Not Found"})


def _policy(tmp_path: Path, organization: _Organization, *args: str) -> Result:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(organization.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("prod", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "prod", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_x"))
    )
    return CliRunner().invoke(policy_group, list(args), obj=runtime)


def test_enforcement_answers_from_the_callers_own_access(tmp_path: Path) -> None:
    organization = _Organization(tool_calls=True, documents=False)

    result = _policy(tmp_path, organization, "enforcement")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "tool calls: enforced",
        "documents: not enforced (document statements are not applied to reads)",
    ]
    assert organization.asked == [
        "/public/v1/policy/principals/me",
        f"/public/v1/policy/principals/user/{ME}/effective-access",
    ]


def test_enforcement_says_when_tool_calls_are_not_enforced(tmp_path: Path) -> None:
    result = _policy(
        tmp_path, _Organization(tool_calls=False, documents=True), "enforcement"
    )

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "tool calls: not enforced (each decision is what the policies would answer)",
        "documents: enforced",
    ]


def test_enforcement_does_not_guess_documents_the_server_left_out(
    tmp_path: Path,
) -> None:
    result = _policy(
        tmp_path, _Organization(tool_calls=True, documents=None), "enforcement"
    )

    assert result.exit_code == 0, result.output
    assert "documents: the server did not say" in result.output
    assert "documents: not enforced" not in result.output


def test_enforcement_json_is_one_boolean_per_surface(tmp_path: Path) -> None:
    result = _policy(
        tmp_path,
        _Organization(tool_calls=False, documents=None),
        "enforcement",
        "--json",
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"tool_calls": False, "documents": None}


def test_me_reports_the_coverage_the_server_worked_out(tmp_path: Path) -> None:
    result = _policy(tmp_path, _Organization(tool_calls=True, documents=True), "me")

    assert result.exit_code == 0, result.output
    assert "Applied now to: tool_calls, documents" in result.output
    assert "Document statements are not applied" not in result.output
