"""``pacific search``: as you over the public API, and as an agent over MCP, read the same way."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from pacific_cli.mcp.fake_server_test import FakeMcpServer, fake_runtime
from pacific_cli.search.commands import search_command


@pytest.fixture
def server() -> FakeMcpServer:
    return FakeMcpServer()


def test_as_you_it_searches_the_public_api_and_lists_each_file_once(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    result = CliRunner().invoke(
        search_command,
        ["board budget", "--top", "5", "--json"],
        obj=fake_runtime(tmp_path, server, signed_in_to_mcp=False),
    )

    assert result.exit_code == 0, result.output
    outcome = json.loads(result.output)
    assert outcome["as_agent"] is None
    assert outcome["files"] == ["memo.pdf", "minutes.pdf", "plan.pdf", "faq.pdf"]
    assert len(outcome["chunks"]) == 8
    assert server.api_searches == [{"query": "board budget", "top_n_results": 5}]
    assert server.calls == [], "no MCP call as yourself"


def test_as_an_agent_it_asks_for_approval_once_and_finds_only_what_the_agent_may_read(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.agent_files["demo_reader"] = ["memo.pdf", "faq.pdf"]
    runtime = fake_runtime(tmp_path, server)
    runner = CliRunner()

    first = runner.invoke(
        search_command,
        ["board budget", "--as", "demo_reader", "--no-browser"],
        obj=runtime,
        env={"COLUMNS": "200"},
    )
    again = runner.invoke(
        search_command,
        ["board budget", "--as", "demo_reader", "--json"],
        obj=runtime,
    )

    assert first.exit_code == 0, first.output
    assert "Approve it at:" in first.output
    assert "/agent-assumptions/requests/tok" in first.output
    assert "2 file(s) as agent demo_reader: memo.pdf, faq.pdf" in first.output
    assert again.exit_code == 0, again.output
    assert "Approve it at" not in again.output, "the approval holds"
    assert json.loads(again.output)["files"] == ["memo.pdf", "faq.pdf"]
    assert json.loads(again.output)["as_agent"] == "demo_reader"
    searches = [args for name, args in server.calls if name == "search_content"]
    assert {args["pacific__original_user_query"] for args in searches} == {
        "board budget"
    }, "typed at the command line, the query is the request the audit log records"


def test_searching_as_an_agent_without_an_mcp_sign_in_says_how_to_get_one(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    result = CliRunner().invoke(
        search_command,
        ["board budget", "--as", "demo_reader"],
        obj=fake_runtime(tmp_path, server, signed_in_to_mcp=False),
    )

    assert result.exit_code == 1
    assert "pacific login --mcp" in result.output


def test_the_old_as_agent_option_still_searches_as_the_agent_but_is_not_listed(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    runtime = fake_runtime(tmp_path, server)
    server.agent_files["demo_reader"] = ["memo.pdf"]

    result = CliRunner().invoke(
        search_command,
        ["board budget", "--as-agent", "demo_reader", "--no-browser", "--json"],
        obj=runtime,
    )
    shown = CliRunner().invoke(search_command, ["--help"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["as_agent"] == "demo_reader"
    assert "--as AGENT_ID" in shown.output
    assert "--as-agent" not in shown.output
