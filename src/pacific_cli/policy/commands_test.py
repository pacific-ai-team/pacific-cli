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
    ADMIN,
    ALICE,
    BACKSTOP,
    CALLS,
    COVERAGE,
    EFFECTIVE_ACCESS,
    GRANT,
    NO_CALLS,
    POLICY,
    PRINCIPAL_SET,
    RESTRICT,
    FakePolicyApi,
)

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakePolicyApi:
    return FakePolicyApi()


def _simulate(tmp_path: Path, api: FakePolicyApi, *args: str) -> Result:
    return _run(tmp_path, api, "simulate", *args)


def _run(tmp_path: Path, api: FakePolicyApi, *args: str) -> Result:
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


def _file(tmp_path: Path, document: dict[str, object]) -> str:
    metadata = document["metadata"]
    assert isinstance(metadata, dict)
    path = tmp_path / f"{document['kind']}-{metadata['name']}.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return str(path)


def test_apply_takes_a_grant_and_ls_lists_permission_policies_by_default(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    applied = _run(tmp_path, api, "apply", "-f", _file(tmp_path, GRANT))
    listed = _run(tmp_path, api, "ls")

    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout)["kind"] == "PermissionPolicy"
    assert api.writes[0].url.path == "/public/v1/policy/permission-policies/sales-crm"
    assert listed.exit_code == 0, listed.output
    (row,) = [
        line.split() for line in listed.output.splitlines() if "sales-crm" in line
    ]
    assert row[:3] == ["sales-crm", "1", "yes"]


def test_a_backstop_is_applied_read_and_removed_as_a_permission_policy(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    applied = _run(tmp_path, api, "apply", "-f", _file(tmp_path, BACKSTOP), "--draft")
    got = _run(tmp_path, api, "get", "salesforce-guardrails")
    removed = _run(tmp_path, api, "rm", "salesforce-guardrails", "--yes")

    assert applied.exit_code == 0, applied.output
    assert api.writes[0].url.params["activate"] == "false"
    assert got.exit_code == 0, got.output
    assert json.loads(got.output)["spec"] == BACKSTOP["spec"]
    assert removed.exit_code == 0, removed.output
    assert removed.stdout.strip() == "Deleted PermissionPolicy salesforce-guardrails"
    assert "salesforce-guardrails" not in api.versions


def test_a_principal_set_is_listed_without_a_kill_switch(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    api.saved[("principal-sets", "sales-team")] = {
        **PRINCIPAL_SET,
        "metadata": {"name": "sales-team", "version": 2},
        "status": {"unresolved_entries": []},
    }

    listed = _run(tmp_path, api, "ls", "--kind", "principal-sets")
    removed = _run(
        tmp_path, api, "rm", "sales-team", "--kind", "principal-sets", "--yes"
    )

    assert listed.exit_code == 0, listed.output
    (row,) = [
        line.split() for line in listed.output.splitlines() if "sales-team" in line
    ]
    assert row[:3] == ["sales-team", "2", "-"]
    assert removed.stdout.strip() == "Deleted PrincipalSet sales-team"


def test_ls_shows_an_inactive_policy_and_a_dash_for_a_kind_without_a_kill_switch(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    for name, version, active in (("on", 1, True), ("off", 2, False)):
        api.versions[name] = version
        api.documents[name] = {**GRANT, "status": {"active": active}}
    api.saved[("detectors", "ssn")] = {
        "kind": "Detector",
        "metadata": {"name": "ssn", "version": 1},
        "status": {},
    }
    api.saved[("detectors", "iban")] = {
        "kind": "Detector",
        "metadata": {"name": "iban", "version": 3},
    }

    policies = _run(tmp_path, api, "ls")
    detectors = _run(tmp_path, api, "ls", "--kind", "detectors")

    assert policies.exit_code == 0, policies.output
    assert detectors.exit_code == 0, detectors.output
    assert [line.split()[:3] for line in policies.output.splitlines()[1:]] == [
        ["on", "1", "yes"],
        ["off", "2", "no"],
    ]
    assert [line.split()[:3] for line in detectors.output.splitlines()[1:]] == [
        ["ssn", "1", "-"],
        ["iban", "3", "-"],
    ]


def test_applying_a_kind_the_server_api_lacks_sends_nothing(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _run(
        tmp_path, api, "apply", "-f", _file(tmp_path, {**GRANT, "kind": "GrantPolicy"})
    )

    assert result.exit_code == 1
    assert "is a GrantPolicy, which the server API this CLI calls does not have" in (
        " ".join(result.output.split())
    )
    assert api.writes == []


def test_a_policy_attaches_to_a_principal_set_by_name(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _run(tmp_path, api, "attach", "sales-crm", "principal_set", "sales-team")

    assert result.exit_code == 0, result.output
    assert "Attached prn:policy:sales-crm to prn:principal-set:sales-team" in (
        result.output
    )


def test_a_backstop_attaches_to_the_organization_and_not_to_a_person(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    api.versions["block-exports"] = 1
    api.documents["block-exports"] = BACKSTOP
    alice = str(ALICE["id"])

    attached = _run(tmp_path, api, "attach", "block-exports", "organization")
    detached = _run(tmp_path, api, "detach", "block-exports", "organization")
    refused = _run(tmp_path, api, "attach", "block-exports", "user", alice)

    assert attached.exit_code == 0, attached.output
    assert "Attached prn:policy:block-exports to organization" in attached.output
    assert "Detached prn:policy:block-exports from organization" in detached.output
    path = "/public/v1/policy/backstops/organization/policies/block-exports"
    assert api.attachments == [
        ("PUT", path, "PermissionPolicy"),
        ("DELETE", path, "PermissionPolicy"),
    ]
    assert refused.exit_code == 1
    assert "422 wrong_target_kind: block-exports is a backstop" in refused.output
    assert "`pacific policy attach NAME organization`" in refused.output


def test_attach_prints_each_warning_the_server_sends(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    api.attach_warnings = [
        {
            "path": "/spec/statements/0",
            "message": "A deny on everyone also stops the grant",
            "code": "deny_beats_grant",
            "suggestions": ["narrow the deny's principals"],
        }
    ]

    result = _run(tmp_path, api, "attach", "block-exports", "organization")

    assert result.exit_code == 0, result.output
    assert (
        "  warning at /spec/statements/0: A deny on everyone also stops the grant "
        "[deny_beats_grant]\n    try: narrow the deny's principals"
    ) in result.output


def test_the_organization_takes_the_backstop_route_with_its_kind(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _run(tmp_path, api, "attach", "default-access", "organization")

    assert result.exit_code == 0, result.output
    assert "Attached prn:policy:default-access to organization" in result.output
    assert api.attachments == [
        (
            "PUT",
            "/public/v1/policy/backstops/organization/policies/default-access",
            "PermissionPolicy",
        )
    ]


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        (
            ("organization", "alice@acme.com"),
            "organization takes no ID_OR_EMAIL_OR_NAME",
        ),
        (("user",), "user needs an ID_OR_EMAIL_OR_NAME"),
    ],
)
def test_attach_refuses_a_target_without_its_name_or_the_organization_with_one(
    tmp_path: Path, api: FakePolicyApi, args: tuple[str, ...], refusal: str
) -> None:
    result = _run(tmp_path, api, "attach", "board-readers", *args)

    assert result.exit_code == 2
    assert refusal in result.output
    assert api.attachments == []


def test_a_candidate_shows_each_change_and_both_counts(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    restrict = tmp_path / "restrict.yaml"
    restrict.write_text(yaml.safe_dump(RESTRICT), encoding="utf-8")

    result = _simulate(
        tmp_path, api, "--as", "alice@acme.com", "--candidate", str(restrict)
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
    result = _simulate(tmp_path, api, "--action", "document:Read")

    assert result.exit_code == 0, result.output
    assert "with candidates" not in result.output
    assert "4 of 4 allowed\n" in result.output
    assert api.simulations == [{"mode": "document", "action": "document:Read"}]


def test_named_documents_not_judged_are_listed(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _simulate(
        tmp_path,
        api,
        "--document",
        "prn:document:uploads/d2",
        "--document",
        "prn:document:uploads/gone",
    )

    assert result.exit_code == 0, result.output
    assert "1 of 1 allowed" in result.output
    assert "Not judged" in result.output and "uploads/gone" in result.output


def test_json_is_the_servers_answer(tmp_path: Path, api: FakePolicyApi) -> None:
    result = _simulate(tmp_path, api, "--json")

    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert (answer["evaluated"], answer["allowed"]) == (4, 4)
    assert answer["documents"][0]["prn"] == "prn:document:uploads/d1"


def test_an_action_the_server_does_not_define_is_refused_before_sending(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    result = _simulate(tmp_path, api, "--action", "document:Teleport")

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


def test_a_write_prints_its_request_id_and_changes_list_it_under_the_same_id(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    applied = _run(tmp_path, api, "apply", "-f", _file(tmp_path, GRANT))
    again = _run(tmp_path, api, "apply", "-f", _file(tmp_path, GRANT), "--overwrite")
    changes = _run(tmp_path, api, "changes")
    as_json = _run(tmp_path, api, "changes", "--json")
    versions = _run(tmp_path, api, "versions", "sales-crm")

    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout)["metadata"]["version"] == 1
    (first,) = re.findall(r"request id: (\S+)", applied.stderr)
    (second,) = re.findall(r"request id: (\S+)", again.stderr)
    rows = json.loads(as_json.stdout)["items"]
    assert [(row["request_id"], row["version"]) for row in rows] == [
        (second, 2),
        (first, 1),
    ]
    assert changes.exit_code == 0, changes.output
    assert re.search(
        rf"version_written\s+PermissionPolicy\s+sales-crm\s+2\s.*{second}",
        changes.output,
    )
    assert versions.exit_code == 0, versions.output
    assert [line.split()[:3] for line in versions.output.splitlines()[1:]] == [
        ["2", "yes", "narrowing"],
        ["1", "widening", str(ADMIN["email"])],
    ]


def test_a_refused_write_prints_the_servers_code_and_its_request_id(
    tmp_path: Path, api: FakePolicyApi
) -> None:
    _run(tmp_path, api, "apply", "-f", _file(tmp_path, GRANT))

    stale = _run(tmp_path, api, "apply", "-f", _file(tmp_path, GRANT))

    assert stale.exit_code == 1
    assert "409 version_conflict" in stale.output
    assert stale.output.rstrip().endswith(f"request id: {api.request_ids[-1]}")
    assert "sk_admin" not in stale.output
