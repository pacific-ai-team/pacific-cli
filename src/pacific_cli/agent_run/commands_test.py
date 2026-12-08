"""``pacific agent-run``: a run shows who it is, and makes a request with a secret it never holds."""

import base64
import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.agent_run.commands import agent_run_group
from pacific_cli.agent_run.service_test import (
    ACCOUNTS,
    AGENT,
    BASE,
    CRM,
    EGRESS,
    ORGANIZATION,
    OWNER,
    STORED,
    FakeAgentRunServer,
    agent_run_runtime,
)
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime


@pytest.fixture
def server() -> FakeAgentRunServer:
    return FakeAgentRunServer()


def _run(runtime: PacificCliRuntime, *args: str) -> Result:
    return CliRunner().invoke(agent_run_group, list(args), obj=runtime)


def test_identity_shows_the_run_its_agent_and_who_answers_for_it(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    runtime = agent_run_runtime(tmp_path, server)

    shown = _run(runtime, "identity")
    as_json = _run(runtime, "identity", "--json")

    assert shown.exit_code == 0, shown.output
    lines = dict(line.split(":", 1) for line in shown.stdout.splitlines())
    assert lines["run"].strip().startswith("wimse://pacific.test/organizations/")
    assert lines["agent"].strip() == str(AGENT)
    assert lines["organization"].strip() == str(ORGANIZATION)
    assert lines["accountable"].strip() == str(OWNER)
    assert json.loads(as_json.stdout)["agent_identity_id"] == str(AGENT)
    assert len(server.token_requests) == 2, "each command is its own run"


def test_request_prints_the_outside_reply_alone_on_stdout(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(runtime, "request", "get", CRM, "--secret", "crm_key")

    assert made.exit_code == 0, made.output
    assert made.stdout.encode() == ACCOUNTS, "nothing else, so it pipes"
    assert "GET https://api.crm.example/v1/accounts with prn:secret:crm_key" in (
        made.stderr
    )
    assert "200 from api.crm.example" in made.stderr
    assert made.stderr.startswith("Run wimse://pacific.test/")
    assert server.outside == [("GET", CRM, f"Bearer {STORED}")]
    assert STORED not in made.output, "the run never holds the secret"


def test_request_sends_headers_and_a_json_body_and_prints_the_reply_as_json(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.allowed = {"POST"}
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(
        runtime,
        "request",
        "POST",
        CRM,
        "-s",
        "crm_key",
        "-H",
        "Accept: application/json",
        "--json-body",
        '{"name": "acme"}',
        "--json",
    )

    assert made.exit_code == 0, made.output
    (sent,) = server.egress_requests
    asked = json.loads(sent.content)
    assert asked["headers"] == {"Accept": "application/json"}
    assert asked["json_body"] == {"name": "acme"}
    reply = json.loads(made.stdout)
    assert reply["status"] == 200
    assert base64.b64decode(reply["body_base64"]) == ACCOUNTS


def test_a_refused_use_exits_nonzero_with_the_check_that_refused_it(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(runtime, "request", "DELETE", f"{CRM}/acme", "--secret", "crm_key")

    assert made.exit_code != 0
    assert made.stdout == ""
    assert "403 not_permitted" in made.stderr
    assert "`secret:Use` on `prn:secret:crm_key`" in made.stderr
    assert server.outside == []


def test_a_held_use_prints_the_approval_link_and_waits(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.held = {"DELETE"}
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(runtime, "request", "DELETE", CRM, "--secret", "crm_key")

    assert made.exit_code == 0, made.output
    assert "Held until approved (self_approval)" in made.stderr
    assert "http://app.pacific.test/approve/abc" in made.stderr
    assert made.stdout.encode() == ACCOUNTS


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        (("-H", "Accept"), "is not a header: write it NAME:VALUE"),
        (("--json-body", "[1, 2]"), "--json-body takes one JSON object"),
        (("--json-body", "{not json"), "--json-body takes one JSON object"),
    ],
)
def test_what_cannot_be_sent_is_refused_before_a_run_starts(
    tmp_path: Path, server: FakeAgentRunServer, extra: tuple[str, ...], said: str
) -> None:
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(runtime, "request", "GET", CRM, "--secret", "crm_key", *extra)

    assert made.exit_code != 0
    assert said in made.stderr
    assert server.token_requests == [], "no identity token is asked for"


def test_a_method_the_egress_does_not_send_is_refused_before_a_run_starts(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    runtime = agent_run_runtime(tmp_path, server)

    made = _run(runtime, "request", "TRACE", CRM, "--secret", "crm_key")

    assert made.exit_code != 0
    assert "write one of GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS" in made.stderr
    assert server.token_requests == [], "no identity token is asked for"


def test_the_agent_key_in_the_environment_runs_over_a_signed_in_profile(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    """A person signed in on the profile sets the agent's key for one command."""
    agent_run_runtime(tmp_path, server, bearer="sk_person")
    as_agent = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(
            profile=None, api_key=SecretStr("sk_agent"), base_url=None
        ),
        http=httpx.Client(transport=httpx.MockTransport(server.handle)),
        requested_profile=None,
    )
    as_person = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(server.handle)),
        requested_profile=None,
    )

    refused = _run(as_person, "identity")
    shown = _run(as_agent, "identity")

    assert refused.exit_code != 0
    assert "403 agent_run_needs_agent_key" in refused.stderr
    assert "Set PACIFIC_API_KEY to the agent identity's key" in refused.stderr
    assert shown.exit_code == 0, shown.output
    assert server.token_requests[-1].headers["authorization"] == "Bearer sk_agent"


def test_the_egress_in_the_environment_serves_a_profile_that_names_none(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    agent_run_runtime(tmp_path, server, egress_url=None)
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(
            profile=None, api_key=None, base_url=None, egress_url=EGRESS
        ),
        http=httpx.Client(transport=httpx.MockTransport(server.handle)),
        requested_profile=None,
    )

    shown = _run(runtime, "identity")

    assert shown.exit_code == 0, shown.output
    assert server.egress_requests[0].url.host == "egress.test"
    assert BASE == runtime.resolved().base_url
