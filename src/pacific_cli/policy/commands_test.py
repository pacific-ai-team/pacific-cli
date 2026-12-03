"""``pacific policy access`` and ``calls`` against the server's recorded replies."""

import json
import re
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.policy.commands import policy_group
from pacific_cli.policy.service_test import CALLS, EFFECTIVE_ACCESS, NO_CALLS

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
    result = CliRunner().invoke(
        policy_group, ["access", "agent", "research_bot"], obj=runtime
    )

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
    result = CliRunner().invoke(policy_group, ["access", "user", ME], obj=runtime)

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
        policy_group, ["access", "agent", "research_bot", "--json"], obj=runtime
    )

    assert result.exit_code == 0, result.output
    expected = json.loads(EFFECTIVE_ACCESS[("agent", "research_bot")].content)
    assert json.loads(result.output) == expected


def test_access_to_an_agent_you_may_not_act_as_says_so(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(
        policy_group, ["access", "agent", "finance_bot"], obj=runtime
    )

    assert result.exit_code == 1
    assert "404 not_found: No such principal" in result.output


def test_calls_print_each_blocked_call_with_what_decided_it(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(
        policy_group,
        ["calls", "--agent-id", "clerk", "--outcome", "blocked"],
        obj=runtime,
    )

    assert result.exit_code == 0, result.output
    assert re.search(r"2026-11-25T10:02:00Z\s+blocked\s+agent clerk", result.output), (
        result.output
    )
    assert "BLOCKED_BY_POLICY agents-read-only/NoDeletes" in result.output
    assert "More:" not in result.output


def test_calls_say_what_allowed_a_call(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        policy_group, ["calls", "--agent-id", "clerk"], obj=runtime
    )

    assert result.exit_code == 0, result.output
    assert "ALLOWED by policy agents-read-only/DriveReads" in result.output


def test_calls_print_api_calls_with_their_answer(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        policy_group,
        ["calls", "--user-id", ADA, "--since", "2026-11-25T10:00:00Z"],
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
        policy_group, ["calls", "--agent-id", "clerk", "--limit", "1"], obj=runtime
    )
    rest = CliRunner().invoke(
        policy_group,
        ["calls", "--agent-id", "clerk", "--limit", "1", "--cursor", NEXT],
        obj=runtime,
    )

    assert first.exit_code == 0, first.output
    assert f"More: pass --cursor {NEXT}" in first.output
    assert rest.exit_code == 0, rest.output
    assert "No calls." in rest.output


def test_calls_json_is_the_servers_reply(runtime: PacificCliRuntime) -> None:
    result = CliRunner().invoke(
        policy_group, ["calls", "--agent-id", "clerk", "--json"], obj=runtime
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

    result = CliRunner().invoke(
        policy_group, ["access", "agent", "research_bot"], obj=runtime
    )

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

    result = CliRunner().invoke(policy_group, ["calls"], obj=runtime)

    assert result.exit_code == 0, result.output
    assert "blocked  agent clerk  (approval)" in result.output
