"""``pacific policy access`` against the server's recorded replies."""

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
from pacific_cli.policy.service_test import EFFECTIVE_ACCESS

ME = "0196f0a2-7c1e-7d3a-9a51-3b2f6c0e8d14"


def _replay(request: httpx.Request) -> httpx.Response:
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
