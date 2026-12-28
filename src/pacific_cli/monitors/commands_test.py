"""``pacific monitors``: the demo's terminal journey, preview to delete."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.monitors.commands import monitors_group
from pacific_cli.monitors.service_test import CONDITION, FakeMonitorsApi

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakeMonitorsApi:
    return FakeMonitorsApi()


def _runtime(tmp_path: Path, api: FakeMonitorsApi) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "local", credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_writer"))
    )
    return runtime


def _run(runtime: PacificCliRuntime, *args: str) -> Result:
    return CliRunner().invoke(
        monitors_group, list(args), obj=runtime, env={"COLUMNS": "200"}
    )


def test_preview_create_list_events_subscribe_and_delete_journey(
    tmp_path: Path, api: FakeMonitorsApi
) -> None:
    runtime = _runtime(tmp_path, api)

    preview = _run(runtime, "preview", CONDITION)
    created = _run(
        runtime,
        "create",
        CONDITION,
        "--name",
        "Leverage over 6x",
        "--subscriber",
        "analyst@example.com",
        "--severity",
        "HIGH",
        "--json",
    )
    monitor_id = json.loads(created.output)["monitor_id"]
    api.fire(UUID(monitor_id))
    listed = _run(runtime, "list")
    shown = _run(runtime, "get", monitor_id)
    events = _run(runtime, "events", monitor_id)
    subscribed = _run(
        runtime, "subscribe", monitor_id, "--subscriber", "pm@example.com"
    )
    deleted = _run(runtime, "delete", monitor_id)
    gone = _run(runtime, "get", monitor_id)

    assert preview.exit_code == 0, preview.output
    assert "entity type: Company (existing type" in preview.output
    assert "Net Leverage" in preview.output and "> 6" in preview.output
    assert created.exit_code == 0, created.output
    assert json.loads(created.output)["conditions_source"] == "compiled"
    assert "Leverage over 6x" in listed.output and "HIGH" in listed.output
    assert "watching: Company" in shown.output
    assert "subscribers: analyst@example.com" in shown.output
    assert "Acme Corp" in events.output and "Net Leverage = 6.4x" in events.output
    assert subscribed.output.strip().endswith("analyst@example.com, pm@example.com")
    assert deleted.output == f"Deleted monitor {monitor_id}\n"
    assert gone.exit_code == 1
    assert "404 monitor_not_found" in gone.output


def test_create_sends_only_what_was_given(tmp_path: Path, api: FakeMonitorsApi) -> None:
    runtime = _runtime(tmp_path, api)

    created = _run(runtime, "create", CONDITION, "--name", "Leverage", "--disabled")

    assert created.exit_code == 0, created.output
    assert api.bodies[-1] == {
        "name": "Leverage",
        "query": CONDITION,
        "subscribers": [],
        "enabled": False,
    }
    assert "switched off" in created.output


def test_reads_with_nothing_to_show_say_so(
    tmp_path: Path, api: FakeMonitorsApi
) -> None:
    runtime = _runtime(tmp_path, api)
    monitor_id = json.loads(
        _run(runtime, "create", CONDITION, "--name", "L", "--json").output
    )["monitor_id"]

    assert _run(runtime, "events", monitor_id).output == "No events yet.\n"
    _run(runtime, "delete", monitor_id)
    assert _run(runtime, "list").output == "No monitors.\n"
    assert json.loads(_run(runtime, "list", "--json").output) == []


def test_delete_json_names_what_was_deleted(
    tmp_path: Path, api: FakeMonitorsApi
) -> None:
    runtime = _runtime(tmp_path, api)
    monitor_id = json.loads(
        _run(runtime, "create", CONDITION, "--name", "L", "--json").output
    )["monitor_id"]

    assert json.loads(_run(runtime, "delete", monitor_id, "--json").output) == {
        "deleted": monitor_id
    }


@pytest.mark.parametrize(
    "args",
    [
        ("create", CONDITION, "--name", ""),
        ("create", CONDITION, "--name", "L", "--subscriber", " "),
        ("preview", ""),
        ("subscribe", "01a248fb-df33-7102-9f59-0520893222f7", "--subscriber", ""),
    ],
    ids=["blank name", "blank subscriber", "blank condition", "blank subscribe"],
)
def test_a_blank_value_is_a_usage_error_before_anything_is_sent(
    tmp_path: Path, api: FakeMonitorsApi, args: tuple[str, ...]
) -> None:
    refused = _run(_runtime(tmp_path, api), *args)

    assert refused.exit_code == 2, refused.output
    assert "must not be empty" in refused.output
    assert api.calls == []


def test_since_is_sent_as_utc(tmp_path: Path, api: FakeMonitorsApi) -> None:
    runtime = _runtime(tmp_path, api)
    monitor_id = json.loads(
        _run(runtime, "create", CONDITION, "--name", "L", "--json").output
    )["monitor_id"]

    _run(runtime, "events", monitor_id, "--since", "2026-12-01")

    assert api.params[-1] == {"since": "2026-12-01T00:00:00+00:00"}


def test_preview_sends_the_condition_as_its_name_cut_to_fit(
    tmp_path: Path, api: FakeMonitorsApi
) -> None:
    _run(_runtime(tmp_path, api), "preview", "x" * 200)

    body = api.bodies[-1]
    assert isinstance(body, dict) and body["name"] == "x" * 64


def test_an_id_that_is_not_a_uuid_is_refused_before_anything_is_sent(
    tmp_path: Path, api: FakeMonitorsApi
) -> None:
    refused = _run(_runtime(tmp_path, api), "get", "leverage")

    assert refused.exit_code == 2
    assert api.calls == []


@pytest.mark.parametrize("status", [403, 409])
def test_a_structured_refusal_echoing_the_key_never_prints_it(
    tmp_path: Path, status: int
) -> None:
    key = "sk_live_echoed_back_by_the_server"

    def echoing(request: httpx.Request) -> httpx.Response:
        sent = request.headers["Authorization"].removeprefix("Bearer ")
        detail = {"reason": "policy_not_permitted", "message": f"{sent} may not"}
        return httpx.Response(
            status, json={"detail": detail}, headers={"X-Request-Id": "req-1"}
        )

    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(echoing)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "local", credential=PacificCliApiKeyCredential(api_key=SecretStr(key))
    )

    refused = _run(runtime, "list")

    assert refused.exit_code != 0
    assert "policy_not_permitted" in refused.output
    assert "[credential] may not" in refused.output
    assert key not in refused.output
