"""The commands end to end: a person sets up a profile, uploads labelled files, writes a policy and attaches it.

The root group is run for real (it builds its own runtime from the
environment); the subcommand journey hands its groups a runtime whose HTTP
client talks to a fake server, which is how ``ctx.obj`` reaches every command.
"""

import ast
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import click
import httpx
import pytest
from click.testing import CliRunner
from pydantic import JsonValue, SecretStr

from pacific_cli.agent_run.keys import PacificCliAgentRunKeyPair
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunIdentityToken,
    PacificCliAgentRunSavedRun,
)
from pacific_cli.auth.commands import (
    auth_group,
    login_command,
    profile_group,
    whoami_command,
)
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliBrowserOpener,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliProbe,
    PacificCliSignedIn,
)
from pacific_cli.documents.commands import upload_command
from pacific_cli.main import pacific_cli
from pacific_cli.policy.commands import policy_group, principals_command

BASE = "http://pacific.test"
ALICE_ID = "0190a1b2-0000-7000-8000-000000000001"
AGENT_ID = "0190a1b2-0000-7000-8000-0000000000a6"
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
        #: The agent identity the key acts as; None for a person's own key.
        self.agent_identity_id: str | None = None
        self.requests = 0
        #: The organization's Policy API is off: the policy routes answer 404.
        self.policy_api_off = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk_live_admin"
        self.requests += 1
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
                        "agent_identity_id": self.agent_identity_id,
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
            if self.policy_api_off:
                return httpx.Response(
                    404,
                    json={"detail": "Not Found"},
                    headers={"X-Request-Id": "req-policy-off"},
                )
            agent: JsonValue = None
            if self.agent_identity_id is not None:
                agent = {
                    "kind": "agent",
                    "id": "deal-bot",
                    "prn": "prn:agent:deal-bot",
                    "name": "Deal bot",
                }
            return httpx.Response(
                200,
                json={
                    "principal": ALICE,
                    "is_admin": True,
                    "groups": [],
                    "session_agent": agent,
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
    assert "auth:    pat" in status.output
    assert "agent:" not in status.output, "a person's own key acts as no agent"
    assert "scope" not in status.output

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


def test_whoami_names_the_agent_an_agent_key_acts_as(
    runtime: PacificCliRuntime, server: FakePacific
) -> None:
    server.agent_identity_id = AGENT_ID

    status = CliRunner().invoke(whoami_command, [], obj=runtime)

    assert status.exit_code == 0, status.output
    assert f"user:    {ALICE_ID}" in status.output
    assert f"acting:  agent deal-bot (Deal bot), for user {ALICE_ID}" in status.output
    assert "`pacific policy get deal-bot --kind agents`" in status.output
    assert "`pacific access agent deal-bot`" in status.output
    assert "--scope" not in status.output and "scope" not in status.output
    assert "sk_live_admin" not in status.output


def test_whoami_says_a_personal_key_acts_as_you_and_points_at_your_policy(
    runtime: PacificCliRuntime, server: FakePacific
) -> None:
    status = CliRunner().invoke(whoami_command, [], obj=runtime)

    assert status.exit_code == 0, status.output
    assert "acting:  you" in status.output
    assert "agent" not in status.output
    assert "`pacific policy me`" in status.output
    assert f"`pacific access user {ALICE['email']}`" in status.output
    assert "scope" not in status.output


def test_whoami_prints_why_the_policy_engine_would_not_answer(
    runtime: PacificCliRuntime, server: FakePacific
) -> None:
    server.policy_api_off = True

    status = CliRunner().invoke(whoami_command, [], obj=runtime)

    assert status.exit_code == 0, status.output
    assert "acting:  you" in status.output
    assert "policy:  the server would not say:" in status.output
    assert "Policy API" in status.output
    assert "request id: req-policy-off" in status.output


@pytest.mark.parametrize(
    "scopes",
    [["documents:write"], ["keys:manage", "admin:write"]],
    ids=["a-data-scope", "beside-keys-manage"],
)
def test_login_refuses_any_scope_but_keys_manage_before_signing_in(
    runtime: PacificCliRuntime, server: FakePacific, scopes: list[str]
) -> None:
    arguments = [part for scope in scopes for part in ("--scope", scope)]

    result = CliRunner().invoke(login_command, arguments, obj=runtime)

    assert result.exit_code == 2
    assert "A key or a sign-in carries no scopes: it acts as you" in result.output
    assert "keys:manage" in result.output
    assert "agent identity's key" in result.output
    assert server.requests == 0, "nothing was sent"


class FakeSignIn(PacificCliOAuthService):
    """The browser sign-in, without the browser: records whether it asked for keys:manage."""

    def __init__(self, http: httpx.Client, *, settings: PacificCliSettings) -> None:
        super().__init__(http, settings=settings)
        self.asked_for: list[bool] = []

    def login(
        self,
        base_url: str,
        *,
        manage_keys: bool,
        open_browser: PacificCliBrowserOpener,
    ) -> PacificCliSignedIn:
        del open_browser
        self.asked_for.append(manage_keys)
        return PacificCliSignedIn(
            credential=PacificCliOAuthCredential(
                access_token=SecretStr("pacific_oat_new"),
                refresh_token=SecretStr("refresh"),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                client_id=PacificCliOAuthClientId("client"),
                issuer=base_url,
                token_endpoint=f"{base_url}/v1/mcp/oauth/token",
                revocation_endpoint=None,
                resource=f"{base_url}/public/v1",
            ),
            probe=PacificCliProbe(auth_type="oauth", user_id=UUID(ALICE_ID)),
        )


@pytest.mark.parametrize(
    ("arguments", "manage_keys", "said"),
    [
        ([], False, f"as user {ALICE_ID} (profile local)."),
        (
            ["--scope", "keys:manage"],
            True,
            f"as user {ALICE_ID} (profile local), able to manage API keys.",
        ),
    ],
    ids=["as-you", "keys-manage"],
)
def test_login_acts_as_you_and_asks_for_keys_manage_only_when_told(
    runtime: PacificCliRuntime, arguments: list[str], manage_keys: bool, said: str
) -> None:
    sign_in = FakeSignIn(runtime.http, settings=runtime.settings)
    runtime.oauth = sign_in

    result = CliRunner().invoke(login_command, arguments, obj=runtime)

    assert result.exit_code == 0, result.output
    assert sign_in.asked_for == [manage_keys]
    assert said in result.output
    assert "scope" not in result.output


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


ONE = "https://api.one.example"
TWO = "https://api.two.example"


def _live_run(*, profile: str | None, api_url: str = ONE) -> PacificCliAgentRunSavedRun:
    """A run whose identity token has ten minutes left: one the egress would still take."""
    key = PacificCliAgentRunKeyPair.generate()
    return PacificCliAgentRunSavedRun(
        private_key=key.seed(),
        public_key=key.public_jwk(),
        identity_token=PacificCliAgentRunIdentityToken("aGVhZGVy.Y2xhaW1z.c2ln"),
        workload=(
            "wimse://pacific.test/organizations/019b0000-0000-7000-8000-000000000001"
            f"/agents/019b0000-0000-7000-8000-000000000002/runs/{key.run_id()}"
        ),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        api_url=api_url,
        egress_url="https://egress.one.example",
        profile=profile,
    )


def _agent_run_env(tmp_path: Path) -> dict[str, str]:
    return {
        "PACIFIC_CLI_CONFIG_DIR": str(tmp_path / "config"),
        # Nothing here may be sent; were it, it would fail fast and not hang.
        "PACIFIC_CLI_HTTP_TIMEOUT": "PT2S",
        "PACIFIC_PROFILE": "",
        "PACIFIC_API_KEY": "sk_agent",
        "PACIFIC_BASE_URL": "",
        "PACIFIC_EGRESS_URL": "",
        "PACIFIC_AGENT_RUN_FILE": "",
    }


def test_pointing_a_profile_at_another_server_ends_the_run_saved_for_it(
    tmp_path: Path,
) -> None:
    """The run was for the old server. Its token has minutes left and the old
    egress would take it, so it goes when the profile moves, as on ``profile rm``."""
    runner = CliRunner()
    env = _agent_run_env(tmp_path)
    settings = PacificCliSettings(config_dir=tmp_path / "config")
    add = ["profile", "add", "foo", "--base-url"]
    runner.invoke(
        pacific_cli, [*add, ONE, "--egress-url", "https://egress.one.example"], env=env
    )
    store = PacificCliAgentRunStore.for_profile("foo", settings=settings)
    store.save(_live_run(profile="foo"))

    same_server = runner.invoke(pacific_cli, [*add, ONE], env=env)
    kept = store.load()
    moved = runner.invoke(pacific_cli, [*add, TWO], env=env)
    shown = runner.invoke(pacific_cli, ["-p", "foo", "profile", "show"], env=env)
    whoami = runner.invoke(pacific_cli, ["-p", "foo", "agent-run", "whoami"], env=env)
    curl = runner.invoke(
        pacific_cli,
        ["-p", "foo", "agent-run", "curl", "--secret", "crm_key", "https://x.example/"],
        env=env,
    )

    assert same_server.exit_code == 0, same_server.output
    assert "agent run" not in same_server.output
    assert kept is not None, "re-adding a profile on its own server keeps its run"
    assert moved.exit_code == 0, moved.output
    assert "Deleted the agent run saved for foo." in moved.output
    assert f"Profile foo -> {TWO}" in moved.output
    assert "Agent egress" not in moved.output
    assert not store.path.exists()
    assert f"server:     {TWO}" in shown.output
    assert "egress" not in shown.output, "the old server's egress is not the new one's"
    for refused in (whoami, curl):
        assert refused.exit_code == 1
        assert "run `pacific agent-run start` first" in refused.stderr
        assert refused.stdout == ""


def test_removing_a_profile_through_the_root_command_deletes_its_run(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    env = _agent_run_env(tmp_path)
    settings = PacificCliSettings(config_dir=tmp_path / "config")
    runner.invoke(pacific_cli, ["profile", "add", "foo", "--base-url", ONE], env=env)
    store = PacificCliAgentRunStore.for_profile("foo", settings=settings)
    store.save(_live_run(profile="foo"))

    removed = runner.invoke(pacific_cli, ["profile", "rm", "foo"], env=env)

    assert removed.exit_code == 0, removed.output
    assert "Deleted the agent run saved for foo." in removed.output
    assert not store.path.exists()


def test_a_run_kept_elsewhere_is_not_used_by_a_profile_that_points_at_another_server(
    tmp_path: Path,
) -> None:
    """``--run-file`` is nobody's to delete on a repoint, so every use checks the server."""
    runner = CliRunner()
    env = _agent_run_env(tmp_path)
    run_file = tmp_path / "runs" / "kept.json"
    PacificCliAgentRunStore(run_file, lock_timeout=timedelta(seconds=5)).save(
        _live_run(profile="foo")
    )
    runner.invoke(
        pacific_cli,
        [
            *["profile", "add", "foo", "--base-url", TWO],
            *["--egress-url", "https://egress.two.example"],
        ],
        env=env,
    )
    agent_run = ["-p", "foo", "agent-run", "--run-file", str(run_file)]

    refused = [
        runner.invoke(pacific_cli, [*agent_run, *command], env=env)
        for command in (
            ["whoami"],
            ["curl", "--secret", "crm_key", "https://x.example/"],
            ["proof", "GET", "/v1/identity"],
            ["probe"],
            # Naming the old egress outright does not bring the run back either.
            ["--egress-url", "https://egress.one.example", "whoami"],
        )
    ]
    still_there = run_file.exists()
    ended = runner.invoke(pacific_cli, [*agent_run, "end", "--json"], env=env)

    for result in refused:
        assert result.exit_code == 1
        assert result.stdout == ""
        assert f"was started against {ONE}" in result.stderr
        assert f"this profile points at {TWO}" in result.stderr
        assert "nothing was sent" in result.stderr
        assert "Could not reach" not in result.stderr
    # Refusing it deletes nothing; ending it is still the person's to do.
    assert still_there
    assert json.loads(ended.stdout) == {"ended": True, "run_file": str(run_file)}
    assert not run_file.exists()


def test_the_profile_code_imports_nothing_of_agent_runs() -> None:
    """What a profile's removal or repointing must drop elsewhere is registered
    by the root command, so ``auth`` knows no other area by name."""
    package = Path(__file__).parent
    offenders = []
    for path in sorted((package / "auth").glob("*.py")):
        if path.name.endswith("_test.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            offenders += [
                f"{path.name}: {name}"
                for name in names
                if name.startswith("pacific_cli.agent_run")
            ]

    assert offenders == []


def _every_help(command: click.Command, *, path: tuple[str, ...]) -> Iterator[str]:
    """``--help`` of ``command`` and of every command under it."""
    with click.Context(command, info_name=" ".join(path)) as context:
        yield command.get_help(context)
    if isinstance(command, click.Group):
        for name, child in command.commands.items():
            yield from _every_help(child, path=(*path, name))


#: A legacy data scope (``tools:read``, ``documents:write``): what a token once
#: carried, and what no credential carries now.
LEGACY_SCOPE = re.compile(r"\b[a-z_]+s:(?:read|write|run|manage)\b")


def test_help_names_no_legacy_scope_and_keeps_actions_and_tool_names_apart() -> None:
    """``tools:read`` (a scope), ``tool:Read`` (a policy action), ``search_content`` (a tool) never blur.

    ``keys:manage`` is the one scope a sign-in may carry, so the only scope
    help names. A policy action is written ``service:Verb``; a catalog tool
    name is snake_case and never followed by ``:``.
    """
    helps = "\n".join(_every_help(pacific_cli, path=("pacific",)))
    readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")

    for text in (helps, readme):
        assert set(LEGACY_SCOPE.findall(text)) <= {"keys:manage"}
        assert not re.search(r"\btool:read\b", text), "an action is tool:Read"
        assert not re.search(r"\bsearch_content:", text)
