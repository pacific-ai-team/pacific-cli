"""The commands end to end: a person sets up a profile, uploads labelled files, writes a policy and attaches it.

The root group is run for real (it builds its own runtime from the
environment); the subcommand journey hands its groups a runtime whose HTTP
client talks to a fake server, which is how ``ctx.obj`` reaches every command.
"""

import json
import re
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.commands import auth_group, profile_group, whoami_command
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential
from pacific_cli.documents.commands import upload_command
from pacific_cli.main import pacific_cli
from pacific_cli.policy.commands import policy_group, principals_command

BASE = "http://pacific.test"
ALICE_ID = "0190a1b2-0000-7000-8000-000000000001"
ALICE_PRN = f"prn:user:{ALICE_ID}"
COVERAGE = {
    "surfaces": ["tool_calls"],
    "document_statements_enforced": False,
    "activation_condition": "active_attached_policy_and_organization_enforce",
}
ALICE = {
    "enforcement_scope": COVERAGE,
    "kind": "user",
    "id": ALICE_ID,
    "prn": ALICE_PRN,
    "name": "Alice",
    "email": "alice@acme.com",
}
POLICY_YAML = """\
api_version: policy.pacific.app/v1alpha1
kind: PermissionPolicy
metadata:
  name: board-readers
spec:
  role: grant
  mode: allowlist
  statements:
    - sid: BoardDecks
      effect: allow
      actions: [document:Read, document:Search]
      resources: ["*"]
      when:
        - {attr: resource.metadata.labels, op: contains, value: board}
"""


class FakePacific:
    """Just the routes this journey calls, answering in the server's shapes."""

    def __init__(self) -> None:
        self.labels: list[str] = []
        self.attachments: list[dict[str, JsonValue]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk_live_admin"
        path, method = request.url.path, request.method
        if path == "/public/v1/test-read":
            # Envelop[ProbeResponse], as the probe route answers.
            return httpx.Response(
                200,
                json={
                    "id": "req-1",
                    "data": {
                        "ok": True,
                        "auth_type": "pat",
                        "user_id": ALICE_ID,
                        "scopes": ["*"],
                    },
                },
            )
        if path == "/public/v1/ingest":
            sent = re.search(rb'name="metadata"\r\n\r\n(.+?)\r\n', request.read())
            assert sent is not None
            self.labels = json.loads(sent.group(1))["labels"]
            return httpx.Response(
                202, json={"job_id": "job-1", "already_started": False}
            )
        if path == "/public/v1/jobs/job-1":
            return httpx.Response(
                200,
                json={
                    "job_id": "job-1",
                    "kind": "ingest",
                    "status": "running",
                    "stage": "searchable",
                    "resource_id": 42,
                },
            )
        if (
            path.startswith("/public/v1/policy/permission-policies/")
            and method == "PUT"
        ):
            body = json.loads(request.content)
            return httpx.Response(
                201,
                json={
                    **body,
                    "metadata": {**body["metadata"], "version": 1},
                    "enforcement_scope": COVERAGE,
                    "statement_enforcement": [],
                },
            )
        if path == "/public/v1/policy/principals/me":
            return httpx.Response(
                200,
                json={
                    "principal": ALICE,
                    "is_admin": True,
                    "groups": [],
                    "policies": {"items": []},
                },
            )
        if path == "/public/v1/policy/principals/user":
            query = request.url.params["q"]
            items = [ALICE] if query in (ALICE["email"], ALICE["name"]) else []
            return httpx.Response(200, json={"items": items, "next_cursor": None})
        attachments = f"/public/v1/policy/principals/user/{ALICE_ID}/policies"
        if path.startswith(f"{attachments}/") and method == "PUT":
            view: dict[str, JsonValue] = {
                "enforcement_scope": COVERAGE,
                "policy": f"prn:policy:{path.rsplit('/', 1)[1]}",
                "target": ALICE_PRN,
                "enforced": False,
                "target_kind": "user",
                "attached_at": "2026-11-25T00:00:00Z",
            }
            self.attachments.append(view)
            return httpx.Response(200, json=view)
        if path == attachments and method == "GET":
            return httpx.Response(
                200,
                json={
                    "enforcement_scope": COVERAGE,
                    "principal": ALICE_PRN,
                    "items": self.attachments,
                    "enforced": False,
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})


@pytest.fixture
def server() -> FakePacific:
    return FakePacific()


@pytest.fixture
def runtime(tmp_path: Path, server: FakePacific) -> PacificCliRuntime:
    settings = PacificCliSettings(config_dir=tmp_path)
    runtime = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(server.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "local",
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_admin")),
    )
    return runtime


def test_root_group_keeps_profiles_in_the_configured_directory(tmp_path: Path) -> None:
    runner = CliRunner()
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path),
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "",
        "PACIFIC_BASE_URL": "",
    }

    added = runner.invoke(
        pacific_cli,
        ["profile", "add", "local", "--base-url", "http://localhost:5001/", "--use"],
        env=env,
    )
    shown = runner.invoke(pacific_cli, ["profile", "show"], env=env)
    other = runner.invoke(pacific_cli, ["-p", "staging", "profile", "show"], env=env)

    assert added.exit_code == 0, added.output
    assert "Profile local -> http://localhost:5001" in added.output
    assert "chosen by current profile" in shown.output
    assert "signed out" in shown.output
    assert other.exit_code == 1
    assert "No profile named 'staging' (chosen by --profile)" in other.output


def test_adding_a_profile_without_use_says_the_current_one_and_how_to_switch(
    tmp_path: Path,
) -> None:
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path),
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "",
        "PACIFIC_BASE_URL": "",
    }

    added = CliRunner().invoke(
        pacific_cli,
        ["profile", "add", "local", "--base-url", "http://localhost:5001"],
        env=env,
    )

    assert added.exit_code == 0, added.output
    assert (
        "Current profile is still prod; pass --use or run "
        "`pacific profile use local` to switch." in added.output
    )


def test_removing_the_built_in_prod_refuses_before_signing_out(
    runtime: PacificCliRuntime,
) -> None:
    removed = CliRunner().invoke(profile_group, ["rm", "prod"], obj=runtime)

    assert removed.exit_code == 1
    assert "prod is built in" in removed.output
    assert "signed out" not in removed.output.lower()


def test_an_empty_config_lists_and_runs_as_the_built_in_prod(tmp_path: Path) -> None:
    runner = CliRunner()
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path),
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "",
        "PACIFIC_BASE_URL": "",
    }

    listed = runner.invoke(pacific_cli, ["profile", "ls"], env=env)
    shown = runner.invoke(pacific_cli, ["profile", "show"], env=env)

    assert re.search(
        r"\*\s+prod \(built-in\)\s+https://api\.pacific\.app\s+signed out",
        listed.output,
    ), listed.output
    assert "profile:    prod  [chosen by built-in default]" in shown.output
    assert "mcp:        https://mcp.pacific.app" in shown.output


def test_an_unreachable_server_is_one_line_not_a_traceback(tmp_path: Path) -> None:
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path),
        "PACIFIC_PROFILE": "",
        "PACIFIC_BASE_URL": "http://127.0.0.1:9",
        "PACIFIC_API_KEY": "sk_live_x",
        "NO_PROXY": "*",
        "no_proxy": "*",
    }

    result = CliRunner().invoke(pacific_cli, ["whoami"], env=env)

    assert result.exit_code == 1
    assert "Could not reach http://127.0.0.1:9/public/v1/test-read" in result.output
    assert "Traceback" not in result.output


def test_upload_write_and_attach_journey(
    runtime: PacificCliRuntime, server: FakePacific, tmp_path: Path
) -> None:
    runner = CliRunner()
    deck = tmp_path / "deck.pdf"
    deck.write_bytes(b"%PDF-1.4 board deck")
    policy = tmp_path / "board-readers.yaml"
    policy.write_text(POLICY_YAML, encoding="utf-8")

    status = runner.invoke(whoami_command, [], obj=runtime)
    assert status.exit_code == 0, status.output
    assert f"user:    {ALICE_ID}" in status.output

    token = runner.invoke(auth_group, ["token"], obj=runtime)
    assert token.output.strip() == "sk_live_admin"

    uploaded = runner.invoke(
        upload_command,
        [str(deck), "-l", "Board", "-a", "deal_stage=diligence", "--wait"],
        obj=runtime,
    )
    assert uploaded.exit_code == 0, uploaded.output
    assert re.search(r"deck\.pdf\s+42\s+running\s+searchable", uploaded.output), (
        uploaded.output
    )
    assert server.labels == ["board"]

    applied = runner.invoke(policy_group, ["apply", "-f", str(policy)], obj=runtime)
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.output)["metadata"]["version"] == 1

    attached = runner.invoke(
        policy_group, ["attach", "board-readers", "user", "alice@acme.com"], obj=runtime
    )
    assert attached.exit_code == 0, attached.output
    assert f"Attached prn:policy:board-readers to {ALICE_PRN}" in attached.output

    listed = runner.invoke(policy_group, ["attached", "user", "Alice"], obj=runtime)
    assert "prn:policy:board-readers" in listed.output
    assert "documents mode is enforce" in listed.output


def test_attaching_to_someone_who_is_not_there_changes_nothing(
    runtime: PacificCliRuntime, server: FakePacific
) -> None:
    result = CliRunner().invoke(
        policy_group, ["attach", "board-readers", "user", "bob@acme.com"], obj=runtime
    )

    assert result.exit_code == 1
    assert "no user matches 'bob@acme.com' exactly" in result.output
    assert server.attachments == []


def test_profile_list_marks_the_current_profile_and_hides_secrets(
    runtime: PacificCliRuntime,
) -> None:
    result = CliRunner().invoke(profile_group, ["ls"], obj=runtime)

    assert re.search(r"\*\s+local\s+http://pacific\.test\s+API key", result.output), (
        result.output
    )
    assert "sk_live_admin" not in result.output


def test_nobody_with_no_policies_gets_an_empty_table(
    runtime: PacificCliRuntime,
) -> None:
    listed = CliRunner().invoke(
        policy_group, ["attached", "user", "Alice"], obj=runtime
    )

    assert listed.exit_code == 0, listed.output
    assert "policies: none attached" in listed.output
    assert "via" not in listed.output


@pytest.mark.parametrize(
    "pasted",
    ["pbpaste | pacific -p prod auth set-key --stdin\npacific auth status", "sk live"],
)
def test_set_key_refuses_what_is_not_one_key_and_keeps_the_old_one(
    runtime: PacificCliRuntime, pasted: str
) -> None:
    stored = runtime.profiles.credentials()

    refused = CliRunner().invoke(
        auth_group, ["set-key", "--stdin"], obj=runtime, input=pasted
    )

    assert refused.exit_code != 0
    assert "not an API key" in refused.output
    assert runtime.profiles.credentials() == stored


@pytest.mark.parametrize("kind", ["user", "users"])
def test_principals_takes_a_kind_singular_or_plural(
    runtime: PacificCliRuntime, kind: str
) -> None:
    result = CliRunner().invoke(
        principals_command,
        [kind, "--query", "alice@acme.com"],
        obj=runtime,
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 0, result.output
    assert ALICE_PRN in result.output


def test_a_profile_takes_an_agent_egress_and_shows_it(tmp_path: Path) -> None:
    runner = CliRunner()
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path),
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "",
        "PACIFIC_BASE_URL": "",
        "PACIFIC_EGRESS_URL": "",
        "PACIFIC_AGENT_RUN_FILE": "",
    }
    add = ["profile", "add", "staging", "--base-url", "https://api.stag.pacific.app"]

    built_in = runner.invoke(pacific_cli, ["profile", "show"], env=env)
    added = runner.invoke(
        pacific_cli,
        [*add, "--egress-url", "https://agent-egress.stag.pacific.app/", "--use"],
        env=env,
    )
    again = runner.invoke(pacific_cli, add, env=env)
    shown = runner.invoke(pacific_cli, ["profile", "show"], env=env)
    replaced = runner.invoke(
        pacific_cli,
        ["profile", "show"],
        env={**env, "PACIFIC_EGRESS_URL": "https://egress.ci.test"},
    )
    helped = runner.invoke(pacific_cli, ["profile", "add", "--help"], env=env)

    assert "egress:     https://agent-egress.pacific.app" in built_in.output
    assert added.exit_code == 0, added.output
    assert "Agent egress:  https://agent-egress.stag.pacific.app" in added.output
    assert "Agent egress:  https://agent-egress.stag.pacific.app" in again.output
    assert "egress:     https://agent-egress.stag.pacific.app" in shown.output
    assert "egress:     https://egress.ci.test" in replaced.output
    assert "--egress-url" in helped.output


def test_agent_run_reads_its_run_file_and_egress_from_the_environment(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    run_file = tmp_path / "runs" / "ci.json"
    env = {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path / "config"),
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "",
        "PACIFIC_BASE_URL": "https://api.ci.test",
        "PACIFIC_EGRESS_URL": "",
        "PACIFIC_AGENT_RUN_FILE": str(run_file),
    }

    ended = runner.invoke(pacific_cli, ["agent-run", "end", "--json"], env=env)
    default = runner.invoke(
        pacific_cli,
        ["agent-run", "end", "--json"],
        env={**env, "PACIFIC_AGENT_RUN_FILE": ""},
    )
    signed_out = runner.invoke(
        pacific_cli,
        ["agent-run", "start"],
        env={**env, "PACIFIC_EGRESS_URL": "https://egress.ci.test"},
    )
    no_egress = runner.invoke(
        pacific_cli, ["agent-run", "start"], env={**env, "PACIFIC_API_KEY": "sk_agent"}
    )
    not_started = runner.invoke(pacific_cli, ["agent-run", "whoami"], env=env)

    assert json.loads(ended.stdout) == {"ended": False, "run_file": str(run_file)}
    assert json.loads(default.stdout) == {
        "ended": False,
        "run_file": str(tmp_path / "config" / "agent-runs" / "_environment.json"),
    }
    # Each of these fails before anything is sent: no server is running here.
    assert signed_out.exit_code == 1
    assert "an agent run needs an agent's own API key" in signed_out.stderr
    assert no_egress.exit_code == 1
    assert "No agent egress is set" in no_egress.stderr
    assert "PACIFIC_EGRESS_URL" in no_egress.stderr
    assert not_started.exit_code == 1
    assert "run `pacific agent-run start` first" in not_started.stderr
    assert not run_file.parent.exists()
