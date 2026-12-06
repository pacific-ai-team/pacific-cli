"""``pacific schemas``: a demo creates a type from a file, edits it, and shows the edit in its history."""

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
from pacific_cli.schemas.commands import schemas_group
from pacific_cli.schemas.service_test import COMPANY_YAML, FakeEntitySchemasApi

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakeEntitySchemasApi:
    return FakeEntitySchemasApi()


def _runtime(tmp_path: Path, api: FakeEntitySchemasApi) -> PacificCliRuntime:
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
        schemas_group, list(args), obj=runtime, env={"COLUMNS": "200"}
    )


def test_apply_get_edit_and_history_journey(
    tmp_path: Path, api: FakeEntitySchemasApi
) -> None:
    runtime = _runtime(tmp_path, api)
    company = tmp_path / "company.yaml"
    company.write_text(COMPANY_YAML, encoding="utf-8")

    created = _run(runtime, "apply", "-f", str(company))
    shown = _run(runtime, "get", "Company")
    company.write_text(
        COMPANY_YAML
        + "  - display_name: Interest Coverage\n    description: EBITDA over interest\n",
        encoding="utf-8",
    )
    edited = _run(runtime, "apply", "-f", str(company))
    draft = _run(runtime, "get", "company", "--draft", "--json")
    history = _run(runtime, "history", "Company")
    listed = _run(runtime, "list")

    assert created.exit_code == 0, created.output
    assert created.output.startswith("Created entity schema Company  ")
    assert "added: Net Leverage, Sector" in created.output
    assert "Net Leverage" in shown.output and "(in use)" in shown.output
    assert edited.exit_code == 0, edited.output
    assert edited.output.startswith("Updated entity schema Company  ")
    assert "added: Interest Coverage" in edited.output
    assert "draft until a FindAll runs it" in edited.output
    body = json.loads(draft.output)
    assert body["draft"] is True and body["visibility"] == "org"
    newest, oldest = (line.strip() for line in history.output.splitlines()[1:])
    assert newest.endswith("+Interest Coverage")
    assert oldest.endswith("created")
    # The list answers the definition in use; the draft's third attribute
    # is not in it until a FindAll runs the edit.
    assert "Company" in listed.output and " 2 " in listed.output


def test_every_read_prints_the_servers_json(
    tmp_path: Path, api: FakeEntitySchemasApi
) -> None:
    runtime = _runtime(tmp_path, api)
    company = tmp_path / "company.yaml"
    company.write_text(COMPANY_YAML, encoding="utf-8")

    receipt = json.loads(_run(runtime, "apply", "-f", str(company), "--json").output)
    listed = json.loads(_run(runtime, "list", "--json").output)
    history = json.loads(_run(runtime, "history", receipt["id"], "--json").output)

    assert set(receipt) == {"id", "created_at"}
    assert [row["id"] for row in listed] == [receipt["id"]]
    assert listed[0]["created_by_name"] == "Matt"
    assert history[0]["is_create"] is True


def test_an_empty_organization_says_so(
    tmp_path: Path, api: FakeEntitySchemasApi
) -> None:
    assert _run(_runtime(tmp_path, api), "list").output == "No entity schemas.\n"
