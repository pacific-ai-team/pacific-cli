"""``pacific policy simulate``: what an administrator reads before applying a change."""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.policy.commands import policy_group
from pacific_cli.policy.service_test import RESTRICT, FakePolicyApi

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakePolicyApi:
    return FakePolicyApi()


def _simulate(tmp_path: Path, api: FakePolicyApi, *args: str) -> Result:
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
        policy_group, ["simulate", *args], obj=runtime, env={"COLUMNS": "200"}
    )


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
