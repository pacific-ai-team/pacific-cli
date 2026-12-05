"""The MCP client against an endpoint that answers in event streams and refuses a stale bearer."""

from pathlib import Path

import pytest

from pacific_cli.auth.types import PacificCliError, PacificCliSessionSlot
from pacific_cli.mcp.fake_server_test import FakeMcpServer, fake_runtime


@pytest.fixture
def server() -> FakeMcpServer:
    return FakeMcpServer()


@pytest.mark.parametrize("json_answers", [False, True])
def test_a_tool_call_initializes_once_and_reads_the_answer_in_either_framing(
    tmp_path: Path, server: FakeMcpServer, json_answers: bool
) -> None:
    server.json_answers = json_answers
    client = fake_runtime(tmp_path, server).mcp_client()

    first = client.call_tool(
        "search_content", arguments={"query": "budget"}, user_query="budget"
    )
    client.call_tool(
        "search_content", arguments={"query": "budget"}, user_query="budget"
    )

    assert server.methods == [
        "initialize",
        "notifications/initialized",
        "tools/call",
        "tools/call",
    ]
    assert not first.is_error
    assert first.body()["chunks"][0]["citation"]["metadata"]["file_name"] == "memo.pdf"


def test_a_refused_bearer_renews_the_mcp_sign_in_and_only_it(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    runtime = fake_runtime(tmp_path, server)
    stale = runtime.profiles.session("prod", slot=PacificCliSessionSlot.MCP)
    assert stale is not None
    server.live_tokens.discard(stale.access_token.get_secret_value())

    runtime.mcp_client().call_tool(
        "search_content", arguments={"query": "budget"}, user_query="budget"
    )

    renewed = runtime.profiles.session("prod", slot=PacificCliSessionSlot.MCP)
    assert renewed is not None
    assert renewed.access_token.get_secret_value() in server.live_tokens
    assert renewed.refresh_token != stale.refresh_token, "the rotation was kept"
    api = runtime.profiles.credentials().profiles["prod"]
    assert api.kind == "api_key", "the API credential was not touched"


def test_an_endpoint_on_a_revision_the_cli_does_not_speak_says_to_upgrade(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    server.protocol_version = "2099-01-01"

    with pytest.raises(PacificCliError, match="Upgrade pacific-cli"):
        fake_runtime(tmp_path, server).mcp_client().call_tool(
            "search_content", arguments={"query": "budget"}, user_query="budget"
        )

    assert "tools/call" not in server.methods


def test_a_profile_not_signed_in_to_mcp_is_told_how(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    runtime = fake_runtime(tmp_path, server, signed_in_to_mcp=False)

    with pytest.raises(PacificCliError, match="pacific login --mcp"):
        runtime.mcp_client()


def test_a_profile_with_no_mcp_endpoint_is_told_how_to_add_one(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    runtime = fake_runtime(tmp_path, server)
    runtime.profiles.add("bare", base_url="http://pacific.test", make_current=True)

    with pytest.raises(PacificCliError, match="--mcp-url URL"):
        runtime.mcp_client()


def test_repointing_the_mcp_endpoint_signs_out_of_the_old_one_and_keeps_the_api_key(
    tmp_path: Path, server: FakeMcpServer
) -> None:
    runtime = fake_runtime(tmp_path, server)

    runtime.profiles.add(
        "prod", base_url="http://pacific.test", make_current=True
    )  # same server, no --mcp-url: keeps everything
    kept = runtime.profiles.session("prod", slot=PacificCliSessionSlot.MCP)
    runtime.profiles.add(
        "prod",
        base_url="http://pacific.test",
        mcp_url="http://other-mcp.test",
        make_current=True,
    )

    assert kept is not None
    assert runtime.profiles.session("prod", slot=PacificCliSessionSlot.MCP) is None
    assert runtime.profiles.credentials().profiles["prod"].kind == "api_key"
    assert runtime.resolved().mcp_url == "http://other-mcp.test"
