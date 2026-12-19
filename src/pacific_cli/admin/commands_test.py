"""``pacific admin dummy-users``: an administrator sets up test members, lists them and clears them away."""

import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.admin.commands import admin_group
from pacific_cli.admin.service_test import FakeDummyUsersApi
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential

BASE = "http://pacific.test"


@pytest.fixture
def api() -> FakeDummyUsersApi:
    return FakeDummyUsersApi()


def _runtime(
    tmp_path: Path, api: FakeDummyUsersApi, *, bearer: str = "sk_admin"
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


def _run(
    runtime: PacificCliRuntime, *args: str, stdin: str | None = None, columns: int = 200
) -> Result:
    return CliRunner().invoke(
        admin_group,
        ["dummy-users", *args],
        obj=runtime,
        input=stdin,
        env={"COLUMNS": str(columns)},
    )


def test_create_list_and_remove_journey(tmp_path: Path, api: FakeDummyUsersApi) -> None:
    runtime = _runtime(tmp_path, api)

    created = _run(runtime, "create", "Test Analyst")
    again = _run(runtime, "create", "Test Analyst")
    banker = _run(runtime, "create", "Test Banker", "--email", "banker", "--json")
    listed = _run(runtime, "list")
    narrow = _run(runtime, "list", columns=60)
    removed = _run(runtime, "remove", "Test Analyst")
    left = _run(runtime, "list", "--json")

    assert created.exit_code == 0, created.output
    assert created.output.startswith(
        "Created dummy user Test Analyst <test-analyst-3f9a1c@acme.com>"
    )
    assert again.output.startswith("Already had dummy user Test Analyst")
    banker_id = json.loads(banker.output)["user_id"]
    assert json.loads(banker.output)["email"] == "banker-3f9a1c@acme.com"
    assert "test-analyst-3f9a1c@acme.com" in listed.output
    assert "banker-3f9a1c@acme.com" in listed.output
    # A narrow terminal wraps what `remove` takes rather than cutting it short.
    assert "…" not in narrow.output
    assert removed.exit_code == 0, removed.output
    assert removed.output.startswith("Removed ")
    assert [d["user_id"] for d in json.loads(left.output)["data"]] == [banker_id]


def test_remove_all_asks_first_unless_told_not_to(
    tmp_path: Path, api: FakeDummyUsersApi
) -> None:
    runtime = _runtime(tmp_path, api)
    _run(runtime, "create", "Test Analyst")

    declined = _run(runtime, "remove", "--all", stdin="n\n")
    assert declined.exit_code == 1
    assert len(api.dummies) == 1

    cleared = _run(runtime, "remove", "--all", "--yes")
    assert cleared.exit_code == 0, cleared.output
    assert cleared.output.startswith("Removed ")
    assert api.dummies == {}

    empty = _run(runtime, "remove", "--all", "--yes")
    assert empty.output == "No dummy users to remove.\n"


@pytest.mark.parametrize("args", [(), ("Test Analyst", "--all")])
def test_remove_takes_names_or_all_but_not_both(
    tmp_path: Path, api: FakeDummyUsersApi, args: tuple[str, ...]
) -> None:
    runtime = _runtime(tmp_path, api)
    _run(runtime, "create", "Test Analyst")

    refused = _run(runtime, "remove", *args, "--yes")

    assert refused.exit_code == 2
    assert "Name the dummy users to remove, or pass --all" in refused.output
    assert len(api.dummies) == 1


def test_a_member_is_told_the_capability_their_role_lacks(
    tmp_path: Path, api: FakeDummyUsersApi
) -> None:
    result = _run(_runtime(tmp_path, api, bearer="sk_member"), "create", "Test Analyst")

    assert result.exit_code == 1
    assert (
        "403 forbidden: This needs the Manage dummy users capability "
        "(manage_dummy_users)" in result.output
    )
    assert "scope" not in result.output
    assert "Traceback" not in result.output
    assert api.dummies == {}
