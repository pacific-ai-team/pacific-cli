"""Acting as an agent: the argument is always the CLI's to add, and an approval is shown and waited on."""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from pacific_cli.agents.commands import agents_group
from pacific_cli.auth.types import PacificCliError
from pacific_cli.mcp.fake_server_test import FakeMcpServer, fake_runtime
from pacific_cli.mcp.service import PacificCliAgentService
from pacific_cli.mcp.types import PacificCliAgentId

AGENT = PacificCliAgentId("demo_reader")
ASKED = "What budget did the board approve?"


class Recorder:
    def __init__(self) -> None:
        self.opened: list[str] = []
        self.said: list[str] = []

    def open(self, *, url: str) -> None:
        self.opened.append(url)


@pytest.fixture
def server() -> FakeMcpServer:
    return FakeMcpServer()


def _service(
    tmp_path: Path,
    server: FakeMcpServer,
    recorder: Recorder,
    *,
    timeout_seconds: int = 30,
) -> PacificCliAgentService:
    runtime = fake_runtime(tmp_path, server)
    return PacificCliAgentService(
        runtime.mcp_client(),
        settings=runtime.settings.model_copy(
            update={"agent_approval_timeout": timedelta(seconds=timeout_seconds)}
        ),
        open_browser=recorder.open,
        notify=recorder.said.append,
    )


def test_a_call_as_an_agent_carries_the_argument_and_one_as_you_does_not(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.approved.add(AGENT)
    agents = _service(tmp_path, server, Recorder())

    agents.call(
        "search_content",
        arguments={"query": "budget"},
        as_agent=AGENT,
        user_query=ASKED,
    )
    agents.call(
        "search_content", arguments={"query": "budget"}, as_agent=None, user_query=ASKED
    )

    (_, as_agent), (_, as_you) = server.calls
    assert as_agent == {
        "query": "budget",
        "pacific__acting_as": "demo_reader",
        "pacific__original_user_query": ASKED,
    }
    assert as_you == {"query": "budget", "pacific__original_user_query": ASKED}


def test_the_first_call_as_an_agent_shows_the_link_waits_and_runs_again_as_the_agent(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.wait_answers = ["pending", "pending", "approved"]
    recorder = Recorder()

    result = _service(tmp_path, server, recorder).call(
        "search_content",
        arguments={"query": "budget"},
        as_agent=AGENT,
        user_query=ASKED,
    )

    assert not result.is_error
    assert recorder.opened == ["http://pacific.test/agent-assumptions/requests/tok"]
    assert recorder.said[0] == "Acting as demo_reader needs your approval."
    assert recorder.said[-1] == "Approved."
    names = [name for name, _ in server.calls]
    assert names == [
        "search_content",
        "wait_for_agent_approval",
        "wait_for_agent_approval",
        "wait_for_agent_approval",
        "search_content",
    ]
    assert server.calls[-1][1]["pacific__acting_as"] == "demo_reader"
    assert server.calls[1][1] == {
        "approval_id": "0190a1b2-0000-7000-8000-00000000a001",
        "pacific__original_user_query": ASKED,
    }


def test_a_denied_approval_stops_without_running_the_call(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.wait_answers = ["denied"]

    with pytest.raises(PacificCliError, match="The approval is denied"):
        _service(tmp_path, server, Recorder()).call(
            "search_content",
            arguments={"query": "budget"},
            as_agent=AGENT,
            user_query=ASKED,
        )

    assert [name for name, _ in server.calls].count("search_content") == 1


def test_waiting_gives_up_at_the_cli_s_limit(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.wait_answers = ["pending"]

    with pytest.raises(PacificCliError, match="Still waiting for approval"):
        _service(tmp_path, server, Recorder(), timeout_seconds=0).call(
            "search_content",
            arguments={"query": "budget"},
            as_agent=AGENT,
            user_query=ASKED,
        )


def test_an_agent_you_cannot_act_as_is_refused_in_the_server_s_words(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    with pytest.raises(
        PacificCliError, match="refused \\(not_permitted\\): There is no agent ghost"
    ):
        _service(tmp_path, server, Recorder()).call(
            "search_content",
            arguments={"query": "budget"},
            as_agent=PacificCliAgentId("ghost"),
            user_query=ASKED,
        )


def test_agents_lists_who_you_may_act_as(tmp_path: Path, server: FakeMcpServer) -> None:
    agents = _service(tmp_path, server, Recorder()).agents()

    assert [agent.agent_id for agent in agents] == ["self", "demo_reader", "no_tools"]
    assert agents[0].is_self_agent
    assert agents[0].tool_classes is None
    assert agents[1].acts_as == "admin@brindlecove.example"
    assert agents[1].tool_classes == ["READ"]
    assert agents[2].tool_classes == []


def test_agents_list_shows_each_agent_s_tool_classes(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    result = CliRunner().invoke(
        agents_group, ["list"], obj=fake_runtime(tmp_path, server)
    )

    assert result.exit_code == 0, result.output
    assert "tool classes" in result.output
    assert re.search(
        r"demo_reader\s+Demo reader\s+admin@brindlecove\.example\s+read", result.output
    ), result.output
    # An allowlist that allows no class says so; no allowlist at all is blank.
    assert re.search(
        r"no_tools\s+No tools\s+admin@brindlecove\.example\s+none", result.output
    ), result.output
    self_row = next(line for line in result.output.splitlines() if "(you)" in line)
    assert re.fullmatch(r"\s*self\s+You \(you\)\s*", self_row), result.output
    assert "scope" not in result.output


def test_agents_list_json_keeps_no_allowlist_apart_from_an_empty_one(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    result = CliRunner().invoke(
        agents_group, ["list", "--json"], obj=fake_runtime(tmp_path, server)
    )

    assert result.exit_code == 0, result.output
    classes = {
        agent["agent_id"]: agent["tool_classes"] for agent in json.loads(result.output)
    }
    assert classes == {"self": None, "demo_reader": ["READ"], "no_tools": []}


def test_the_approval_prompt_is_the_cli_s_words_not_the_model_s(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    recorder = Recorder()

    _service(tmp_path, server, recorder).call(
        "search_content",
        arguments={"query": "budget"},
        as_agent=AGENT,
        user_query=ASKED,
    )

    assert not any("wait_for_agent_approval" in line for line in recorder.said)
