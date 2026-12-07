"""``pacific connectors``: list, show, connect, requests, cancel, ask-admin and allow, end to end."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.connectors.commands import connectors_group
from pacific_cli.connectors.service_test import FakeConnectorsApi

BASE = "http://pacific.test"


def _runtime(
    tmp_path: Path, api: FakeConnectorsApi, *, bearer: str
) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "local", credential=PacificCliApiKeyCredential(api_key=SecretStr(bearer))
    )
    return runtime


def _run(runtime: PacificCliRuntime, *args: str) -> Result:
    return CliRunner().invoke(
        connectors_group, list(args), obj=runtime, env={"COLUMNS": "200"}
    )


def test_list_shows_where_each_purpose_stands_for_the_caller(tmp_path: Path) -> None:
    api = FakeConnectorsApi()

    admin = _run(_runtime(tmp_path, api, bearer="sk_admin"), "list")
    member = _run(_runtime(tmp_path, api, bearer="sk_member"), "list")

    assert admin.exit_code == 0, admin.output
    rows = {line.split()[0]: line.split()[2:] for line in admin.output.splitlines()[1:]}
    assert rows["gmail"] == ["connected", "you", "can", "allow"]
    assert rows["google-drive"] == ["can", "connect", "can", "connect"]
    assert rows["sharepoint"] == ["-", "you", "can", "allow"]
    assert "linear" not in member.output and "sharepoint" not in member.output


def test_list_connected_and_json(tmp_path: Path) -> None:
    api = FakeConnectorsApi()
    runtime = _runtime(tmp_path, api, bearer="sk_member")

    connected = _run(runtime, "list", "--connected", "--json")

    assert connected.exit_code == 0, connected.output
    assert [row["connector_id"] for row in json.loads(connected.output)] == ["gmail"]
    assert api.params[0]["connected_only"] == "true"


def test_show_prints_why_and_what_to_do(tmp_path: Path) -> None:
    shown = _run(
        _runtime(tmp_path, FakeConnectorsApi(), bearer="sk_member"), "show", "linear"
    )

    assert shown.exit_code == 0, shown.output
    assert shown.output.splitlines() == [
        "Linear  linear",
        "  MCP: not allowed",
        "    An admin has not allowed this.",
        "    next: ask_an_admin",
    ]


def test_connect_prints_the_consent_link_then_requests_and_cancel(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, FakeConnectorsApi(), bearer="sk_member")

    opened = _run(
        runtime,
        "connect",
        "google-drive",
        "--purpose",
        "mcp",
        "--reason",
        "Read my inbox",
        "--json",
    )
    request_id = json.loads(opened.output)["id"]
    listed = _run(runtime, "requests")
    cancelled = _run(runtime, "cancel", request_id)

    assert opened.exit_code == 0, opened.output
    assert json.loads(opened.output)["missing_purposes"] == ["MCP"]
    assert request_id in listed.output and "pending" in listed.output
    assert cancelled.exit_code == 0, cancelled.output
    assert "state: cancelled" in cancelled.output


def test_connect_without_json_points_at_the_consent_url(tmp_path: Path) -> None:
    opened = _run(
        _runtime(tmp_path, FakeConnectorsApi(), bearer="sk_member"),
        "connect",
        "google-drive",
        "--reason",
        "Read my inbox",
    )

    assert opened.exit_code == 0, opened.output
    assert "open: https://pacific.test/consent/" in opened.output
    assert "to connect: MCP" in opened.output


def test_connect_to_a_connected_connector_says_it_is_ready(tmp_path: Path) -> None:
    opened = _run(
        _runtime(tmp_path, FakeConnectorsApi(), bearer="sk_member"),
        "connect",
        "gmail",
        "--reason",
        "Read my inbox",
    )

    assert opened.exit_code == 0, opened.output
    assert "Nothing to connect: it is ready." in opened.output
    assert "open:" not in opened.output


def test_connect_with_no_consent_links_points_at_the_request_url(
    tmp_path: Path,
) -> None:
    api = FakeConnectorsApi()
    api.consent_links = False

    opened = _run(
        _runtime(tmp_path, api, bearer="sk_member"),
        "connect",
        "google-drive",
        "--reason",
        "Read my files",
    )

    assert opened.exit_code == 0, opened.output
    assert "open: https://pacific.test/connect/" in opened.output
    assert "consent" not in opened.output


@pytest.mark.parametrize(
    ("command", "reason", "message"),
    [
        (("connect", "gmail"), "  ", "at least 1 characters"),
        (("connect", "gmail"), "x" * 501, "at most 500 characters"),
        (("ask-admin", "linear", "--purpose", "MCP"), "ab", "at least 3 characters"),
        (("ask-admin", "linear", "--purpose", "MCP"), "x" * 501, "at most 500"),
    ],
)
def test_a_reason_the_route_would_refuse_is_a_usage_error(
    tmp_path: Path, command: tuple[str, ...], reason: str, message: str
) -> None:
    api = FakeConnectorsApi()

    result = _run(
        _runtime(tmp_path, api, bearer="sk_member"), *command, "--reason", reason
    )

    assert result.exit_code == 2
    assert message in result.output
    assert api.bodies == []


def test_ask_admin_then_allow(tmp_path: Path) -> None:
    api = FakeConnectorsApi()

    asked = _run(
        _runtime(tmp_path, api, bearer="sk_member"),
        "ask-admin",
        "linear",
        "--purpose",
        "MCP",
        "--reason",
        "Triage my issues",
    )
    refused = _run(
        _runtime(tmp_path, api, bearer="sk_member"), "allow", "linear", "--for", "mcp"
    )
    allowed = _run(
        _runtime(tmp_path, api, bearer="sk_admin"), "allow", "linear", "--for", "MCP"
    )

    assert asked.output.strip() == "Asked 2 admins."
    assert refused.exit_code == 1 and "403 not_admin: Admins only." in refused.output
    assert allowed.exit_code == 0, allowed.output
    assert "MCP: can connect" in allowed.output
